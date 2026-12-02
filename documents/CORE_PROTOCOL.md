# Core protocol `aurora-core/1` (R499)

`aurora-rs --core [--web] --config FILE --model ID` runs Aurora's agent loop for a
front end written in another language. Today that is Python's `Engine`: the
TUI, the classic REPL, headless runs and the web page keep their Python front
ends and run each turn's loop in Rust (`aurora/rustcore.py`). Rust is the
default since R508 and the only loop since R700: without `aurora-rs` a turn
fails with the install hint. The binary is the
first of: `AURORA_RS`, `aurora-rs` on `PATH`, this checkout's
`target/release/aurora-rs`, then `target/debug/aurora-rs`. A debug build is
used when no release build exists, so run `./install.sh` (a release build) on a
machine that serves the web page.

## What runs where
- **Python (the front end):** the question about a secret in the prompt, budgets, the `user` and `assistant` session records, `tool` records
  (from the `tool_result` events), costs, everything on screen.
- **Rust (the core):** model requests, tool calls, the approval gate with the
  allow and deny rules, checkpoints (R494), every secret scan, the built-in tools (R708), every compaction (R154, R706), the extension host (R495). It writes no
  session file itself: every other record it would write (`approval`,
  `compact`) is sent as a `log` message for the front end to write.

## Transport
One JSON object per line, UTF-8, on the core's stdin (requests) and stdout
(messages). The core writes `ready` once, then answers one `turn` at a time.
Close stdin or send `shutdown` to stop it. During a turn this cancels it: the core
sends `done` and exits. Whatever else the core prints goes to stderr.

Failures (R703): after `cancel` the front end kills a core silent for 15 seconds.
A stdout line that is not a JSON object with `ev` ends the turn and the core.
A message may be at most 256 MiB; the core answers an unreadable request with
`error`, cancels the turn, sends `done` and exits (R705). Either way the history stays as it was sent and the next turn starts a new core.

## Messages
| Direction | Message | Fields |
|---|---|---|
| ← | `{"ev":"ready"}` | `protocol` (`"aurora-core/1"`), `model`, `tools` (names), `features` (`["plan", "compact"]`, R674, R706: an adapter refuses a core without both) |
| → | `{"op":"turn"}` | `messages` (the history, ending in the new user message), `prompt` (its text: labels checkpoints), `auto_approve`, `max_iterations`, `compaction` {`auto`, `threshold_pct`, `keep_recent_tokens`, `context_limit`, `used`, `count`}, `system` (Python's system prompt, R506), `tools` (false: no tools this turn), `steer` (true: the adapter answers `steer`, R639), `secret_allowlist` and `secret_session_keep` (value hashes, R507), `session_rules` ({tool: [rule]}, R507) |
| ← | `{"ev":"event"}` | `type`: `text` {chunk}, `think` {chunk}, `tool_start` {name, args}, `tool_result` {name, output, args: `{}` for a call skipped without being considered}, `usage` {input_tokens, output_tokens, cached_input_tokens}, `spend` (the same counts for a compaction summary, R712, or a reply without usage, R720), `notice` {message} |
| ← | `{"ev":"log"}` | `event`, `data`: a session record in Python's format |
| ← | `{"ev":"approve"}` | `id`, `tool`, `args`, `diff`. Answer `y`, `n`, `a`, `d`, `s`, `c`, `t`, `o`, or `[key, note]` |
| ← | `{"ev":"continue"}` | `id`, `iterations`. Answer `true`, `false`, `["silent", ""]` or `[true, guidance]` |
| ← | `{"ev":"secret"}` | `id`, `context`, `summary` (the kinds found, never the values). Answer `keep`, `redact`, `always` or `stop` |
| ← | `{"ev":"budget"}` | `id`, after a reply with tool calls (R507). Answer `["ok"\|"warn"\|"stop", message]` |
| ← | `{"ev":"plan"}` | `id`, before every gated call, only if the turn set `plan` (R674). Answer `false` to let it run; anything else refuses it (plan mode) |
| ← | `{"ev":"steer"}` | `id`, at a round's last tool result, only if the turn set `steer` (R639). Answer the lines typed mid-turn (a list, may be empty) |
| ← | `{"ev":"provider"}` | with `--provider-bridge` (R505): `id`, `model`, `messages`, `system`, `tools`. Stream `{"op":"provider_chunk","kind":"text"\|"think"\|"notice","chunk"}`, then answer `{"result":{…},"assistant_message":{…}}` or `{"error":…,"malformed":bool}` |
| → | `{"op":"answer"}` | `id`, `value` |
| → | `{"op":"cancel"}` | stops the running turn (Esc / Ctrl+C) |
| → | `{"op":"compact"}` | R706, between turns: `messages`, `system`, `keep_recent_tokens` (0: all), `require_summary`, `context_limit`, `used` |
| ← | `{"ev":"compacted"}` | `messages`, `folded`, `summarized`, `failure` (why nothing was removed), `used` |
| ← | `{"ev":"done"}` | `messages` (the history after the turn), `turn` {input_tokens, output_tokens, billed_input, cached_input, reasoning_tokens, reasoning_chars, iterations, last_request_latency, gen_tokens, gen_secs, last_output_tokens, cancelled, stopped, degraded, error, auto_approve, compactions, secret_allowlist, secret_session_keep, session_rules} |

## States and who moves them (R713)
| State | Legal requests | Anything else | Left by |
|---|---|---|---|
| starting | none | read once `ready` is out | core: `ready` (the front end waits 60 s) |
| idle | `turn`, `compact`, `shutdown`; `answer` and `cancel` do nothing | `error`, stays idle | front end: `turn`, `compact`; end of input or `shutdown` ends the core |
| turn or compaction running | `answer`, `provider_chunk`, `cancel`, `shutdown` | a known or unknown `op`: `error` ("busy"), goes on; an unreadable line: `error`, cancel, `done`, exit | core: `done` or `compacted` |
| question open (inside a turn) | as above; the `answer` with its `id` closes it | | front end: the answer, or `cancel` |

- **Unreadable** is not JSON, not UTF-8, too long, or without a text `op`. The front end does the same: a line that is not
  an object with a known `ev`, or a question without a whole-number `id`, kills the core and ends the turn.
- **Answers** are matched by `id` only. The first one counts; an unknown, early or repeated one is dropped.
- **An unreadable value** refuses: `approve` and `secret` stop, `continue` stops, `plan` stays on, `budget` stops, `steer` is empty.
- **No `done`** (exit, crash, broken pipe): the front end keeps the history it sent, says so, and the next turn starts a
  new core from it. A turn the core refused before anything ran is `CoreUnavailable`. Tool effects stay; checkpoints
  cover them.
- **Cancel** while streaming, in a tool, or at a question ends in `done` with `cancelled`; no further tool runs, and
  every tool call has a result. The core is idle again. A core silent for 15 s is killed.
- **Front end gone** (end of input): as a cancel, then exit.
- **Resources:** 256 MiB a line each way; the sender does not split. One turn at a time.

Suites: `tests/test_rust_protocol_server_r713.py` speaks to the core without the adapter;
`tests/test_rust_protocol_adapter_r713.py` runs the adapter against a scripted core.

## Spend limit (R712, R720)
- Python's `Engine` sets the limits, prices usage and keeps `spend.json`. The core asks after every reply with tool calls
  and enforces: only `["ok", …]` and `["warn", …]` go on. A front end that is gone or raises ends the turn.
- A reply without tool calls is not asked about; the next prompt is refused instead. The check adds
  the next request's prompt (at the cache price) and side questions under way, and stops when that would pass the limit.
  What remains: the length of one reply is not known beforehand, and other Aurora processes are seen only once their
  spending is written. `aurora-rs -t` does not look ahead.
- Spend is what the provider's usage says times the listed price. A reply whose usage never arrives (cut, cancelled,
  not reported) is estimated at 4 characters a token and sent as `spend`. A request that fails outright, and a model
  without a price, count as 0. It is not reconciled with the provider's bill.
- Side questions, "explain", commit drafts and compaction are checked before they start and counted after.
- `aurora-rs -t` has no engine: it applies `daily_budget_usd` itself on the same file and lock.

## Not in version 1
The `e` (explain) answer at a gate: the adapter answers it itself (R605).

## `--secrets-scan`
The front ends' scanner (R707), a separate process: one JSON string per line on
stdin; for each, one line `[[kind, start, end], …]`, positions in characters, in order, not overlapping.

The contract (R711): `crates/aurora-core/src/secrets.rs` is the only detector; `aurora/secrets.py` asks it and only
redacts, as the core does for what it scans itself. `tests/pysecrets.py` is a reference for the tests, not shipped.
One scanner lives per front-end process, started at the first scan, replaced when the binary changes or it exits, and
ended by its closed input. A missing binary, an exit, no answer in 60 s, an answer that is not exactly the above, or an
interrupt discards the process; the text counts as not scanned (`CoreUnavailable`) and is not sent. Asking keep, redact
or stop is the front end's. Not detected: a token split by a line break or an invisible character.

## `--web`
For the web page (R500): file tools pass the path guard (R450) and commands are
boxed unless `runtime.sandbox: off` (R475). Without `--web` they are boxed when
it is `all`, the default (R606). The page's own approval rules stay
in its front end, which answers `approve`.
