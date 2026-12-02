# Aurora — Requirements: Sessions, checkpoints & storage

Session records, checkpoints and the shadow repo, atomic writes, compaction, history.
Part of the index in [`../REQUIREMENTS.md`](../REQUIREMENTS.md); numbers are shared across all files.

4. **R229 — `compact.clip_transcript` stays inside its own budget.** The
   returned string must never exceed `max_tokens * CHARS_PER_TOKEN`
   characters. The elision marker counts against that budget, not on top of
   it: it used to be spliced in after head and tail had already consumed the
   whole limit, so a function whose only job is making an over-sized request
   fit returned ~90 characters more than asked, every time — most of the
   budget when the caller is nearly out of window, which is exactly when it
   is called. When the budget cannot hold head, tail and marker together,
   the bound wins and the text is hard-truncated without a marker. Also:
   `flatten_history`'s `tool` branch must render a null `content` as empty
   (R222's rule); it alone still used the raw `.get` and printed `None`.

7. **R232 — the session record must reach the file inside the flock.**
    `Session.log` writes through a buffered text stream, so `f.write()` only
    fills a userspace buffer — the `write()` syscall happens at flush. The
    flush must therefore happen inside the `flock`ed region, before
    `LOCK_UN`. Releasing first meant R170f's lock serialized nothing that
    actually touched the file: for a record larger than the 8KB buffer — a
    tool result, which is most of a session log's bytes — the writer flushed
    whole chunks under the lock and left the remainder to flush after it, so
    a second process resumed onto the same session id could append between
    those chunks and produce a physically interleaved, unparseable line.
    That is the exact corruption the lock was added to prevent.

9. **R234 — every atomic write fsyncs its parent directory.** Both
   `paths.write_text_atomic` and `paths.write_bytes_atomic` must fsync the
   parent directory fd *after* `os.replace`, not just the temp file's
   contents before it. Fsyncing only the file makes the new inode's data
   durable while leaving the rename that publishes it as an unflushed
   directory-metadata write — a power loss in that window discards the
   rename and the OLD file survives. R171 established this for
   `write_text_atomic`; `write_bytes_atomic` was left without it, and it is
   the writer the encrypted key store uses, i.e. the single file whose loss
   cannot be recovered from anywhere else. The shared step lives in
   `paths._fsync_dir` so the two writers cannot drift apart again.

12. **R237 — the bootstrap prompt is fetched with a cap and persisted
    atomically.** `bootstrap.fetch_url` must stream with a byte cap
    (`_FETCH_CAP`), not `c.get(url).text`, which reads an arbitrarily large
    body fully into memory before any caller can inspect it —
    `web_extension.web_fetch` already streams around exactly this, and the
    content here is used far more dangerously: it is sent verbatim as the
    first TOOL-ENABLED turn, and the URL is re-fetched at startup, so an
    oversized or hijacked body recurs every session. `bootstrap.save` and
    `refresh_from_source` must write through `paths.write_text_atomic`
    (R146a), for both the prompt and its `.source` sidecar; a plain
    `write_text` truncates on a crash mid-write and the next session then
    runs a truncated prompt with tools enabled.

15. **R240 — the per-file snapshot cap bounds the READ, not just the store.**
    `rewind.snapshot_before_write` must reject an oversized target from its
    `stat()` size, before calling `read_bytes()`. The check ran on
    `len(data)` *after* the read, which caps what gets written into the
    marker while doing nothing about the allocation — the exact spike
    `MAX_SNAPSHOT_BYTES` was introduced to prevent, given this function sits
    directly on the approval path and its target is whatever file the model
    chose to edit. Measured before the fix: a 63MB file peaked at 63MB of
    allocation and was then discarded by a 21MB cap; after, 0. A second
    `len(data)` check stays, for a file that grows between the stat and the
    read. The marker itself is written through `_atomic_write_bytes` rather
    than `write_text` — the same truncate-first hazard that function was
    added for in R193: a crash mid-write leaves a half-written marker while
    the mutation it records proceeds anyway, so `/undo` silently has nothing
    to offer for a write that did happen.

16. **R241 — the model's file mutations are written atomically.**
    `tools.write_file`, `tools.edit_file` and `tools.apply_patch` must go
    through `paths.write_text_preserving`, never `Path.write_text`.
    `write_text` truncates the file and then writes, so a crash, ENOSPC, or
    a kill in that window leaves the user's source file truncated or empty.
    Aurora already treats this as unacceptable in the *reverse* direction —
    `rewind._atomic_write_bytes` (R193) exists precisely so an undo cannot
    leave a file empty — while the forward path, which is what actually
    edits a user's tree, had no such protection.
    `write_text_preserving` additionally must:
    - **preserve the existing mode.** `os.replace` adopts the temp file's
      mode and `mkstemp` creates `0600`, so a naive atomic write turns an
      executable script into a private, non-executable file.
    - **follow symlinks.** `os.replace` on a symlink swaps the LINK for a
      regular file, orphaning the file the user meant to edit;
      `Path.write_text` wrote through it.
    - leave a **new** file at the umask's permissions, not `mkstemp`'s
      `0600`.

44. **R274 — nested git repos are never claimed as checkpointed, and never
   disable checkpoints.** `git add -A` records a repository nested below the
   checkpoint root (a sub-repo when Aurora runs from `~/projects` or `~`,
   a submodule, a vendored checkout) as a gitlink, a commit pointer rather
   than its files, so `/rewind` cannot restore anything inside it. Yet
   `covers()` returned True, so the approval prompt's "cannot undo" note
   never appeared. `covers()` now returns False for any path under a nested
   `.git`. Found while testing it: an embedded repo with NO commit makes
   `git add -A` abort entirely, and `checkpoint()` swallowed that, so one
   fresh `git init` below cwd silently meant no checkpoints for the whole
   project. Every shadow-repo `add -A` now runs with `--ignore-errors`.

   **Test:** `test_covers_is_false_inside_a_nested_repo` (also asserts the
   gitlink reality), `test_covers_still_true_in_the_project_repo_itself`,
   `test_a_commitless_nested_repo_does_not_disable_checkpoints`.

45. **R275 — a checkpoint is bounded by what changed, not by how big it is.**
   `checkpoint()` runs `git add -A` synchronously before every approved
   call, and git hashes and compresses each new or changed file in full.
   Measured: a single 800MB file blocked the first approval for 16.9s and
   copied 801MB into `AURORA_HOME/checkpoints`, and past the 60s `_git`
   timeout the checkpoint silently did not exist. Before each add, every
   new-or-modified file over `MAX_CHECKPOINT_FILE_BYTES` (50MB) is written
   into the shadow repo's `info/exclude`. It is listed via `git ls-files -o
   -m`, so the cost is a stat per changed file, and names are escaped so
   glob characters match literally. A cwd that is `$HOME` or the filesystem
   root gets no checkpoints at all, and `covers()` returns False there so
   the approval prompt says so. Tracked files committed before this change
   are not retroactively excluded.

   **Test:** `test_checkpoint_leaves_out_files_over_the_cap`,
   `test_checkpoint_is_bounded_by_changed_file_count_not_bytes` (200MB sparse
   file, <3s), `test_no_checkpoint_and_honest_covers_for_home`.

46. **R276 — a session's rotated parts 10+ are parts, not new sessions.**
   `_ROTATED_RE` was `\.([2-9][0-9]*)\.jsonl$`, which needs the first digit
   to be 2-9, so `<id>.10.jsonl` through `.19`, `.100`–`.199`, … were read
   as a separate base session named `<id>.10`. After ~45MB (9 parts) a long
   session grew phantom entries in `/sessions`, `/resume` and `/search`,
   and `usage_all_sessions` (`/cost`) counted those parts twice. It now
   accepts any part number ≥ 2 without a leading zero.

   **Test:** `test_rotated_parts_past_nine_are_not_phantom_sessions` (12+
   parts: one session, 40 turns counted once).

50. **R280 — every shadow-repo index operation holds the repo lock.** R191 put
   `checkpoint()` and `prune()` under `_repo_lock`, but `diff_since`,
   `undo_preview`, `undo_diff`, `undo`'s reset and `restore`'s
   reset/clean/tag ran unlocked. `/diff` is side-safe (R253), so it runs
   concurrently with the worker's `checkpoint()`. Two `git add -A`s on one
   index collide on `index.lock`, and `checkpoint()` swallows the failure:
   an approved mutation then ran with no checkpoint (R191's lost-checkpoint
   class again). Measured before the fix: the race test lost checkpoints on
   every run. The lock is taken per operation, never nested, since
   `undo` → `undo_preview` and `restore` → `checkpoint` each lock
   separately.

   **Test:** `test_concurrent_diff_never_loses_a_checkpoint` (3 threads of
   diff/undo_preview against 25 checkpoints; 0 lost).

56. **R286 — a project bootstrap prompt must be trusted before it runs.** A
   `.aurora/bootstrap.md` in cwd overrides the global prompt and was offered
   at startup with Enter = yes, after showing only a 70-character first
   line, as a tool-enabled first turn. Cloning someone else's repo and
   pressing Enter ran their instructions, and existing allowlist rules or
   `/auto-approve` then executed them unprompted. `_run_bootstrap`, which
   every path uses (startup, `/reset`'s re-run, `/bootstrap run`), now
   shows an untrusted project prompt in full (up to 4000 chars) and asks
   with default NO. Approval is recorded per machine as path → SHA-256 in
   `AURORA_HOME/trusted_bootstraps.json`, so an edited prompt asks again.
   The global prompt is the user's own and needs no record.

   **Test:** `test_untrusted_project_bootstrap_defaults_to_not_running`,
   `test_trusted_project_bootstrap_runs_until_its_content_changes`,
   `test_global_bootstrap_needs_no_trust_record`.

61. **R291 — history over the auto-compact threshold is folded before a turn's
   FIRST request.** The folds ran mid-turn from round 2 on (R154) and at the
   end of a turn (R118). Nothing checked before round 1, so when
   `--continue`, `--resume` or `/resume` restored an oversized log, the
   first request went out over the window. Measured: a 46MB session
   restored as 5000 messages ≈ 1.04M estimated tokens. The request was
   rejected (or, on a large-context remote model, billed in full) before
   any fold could run. `Engine.send` now runs `_maybe_auto_compact` before
   appending the user message, where history still ends on an assistant
   message. Below the threshold it's a no-op.

   **Test:** `test_resumed_history_is_folded_before_the_first_request`
   (400 restored messages → the first real request carries fewer).

66. **R296 — the checkpoint size cap persists, and costs one cheap scan.** Two
   defects in R275, found by measuring it:
   - **It only worked once.** The exclude list was rebuilt from what git
     listed, and an already-excluded file is no longer listed, so the second
     checkpoint dropped it from the list and `add -A` snapshotted it anyway.
     Verified: `big.bin` absent at checkpoint 0 and present at 1 and 2.
     Excluded paths are now remembered in `info/aurora-large` and
     re-checked, so a file that shrinks below the cap is snapshotted again.
     A tracked file that grows past it is dropped from the index once,
     since excludes never apply to tracked paths.
   - **It doubled the per-approval cost.** `ls-files -o -m` took 93ms on a
     50k-file tree, more than the `add -A` (40ms) it guarded.
     `status --porcelain -uall --no-renames` gives the same answer in ~35ms.
     Measured per approval on that tree: 180ms → ~130ms.

   **Test:** `test_big_file_stays_excluded_across_checkpoints`,
   `test_a_file_that_shrinks_is_snapshotted_again`,
   `test_an_already_tracked_file_that_grows_is_dropped`,
   `test_one_status_scan_per_checkpoint`.


- **R479 — The Rust core reads and writes Aurora's files in Python's formats (owner, 2026-11-24).**
  `aurora-storage` finds AURORA_HOME the same way (`$AURORA_HOME`, then `~/.aurora-path`, then `~/.aurora`) and makes it
  private (R450); loads `config.yaml` with `${VAR}` expansion and `config.local.yaml` laid over it (maps merge, lists
  replace) to the same parsed value as `aurora.config.load_config`; writes session JSONL line by line exactly as
  Python does (`json.dumps(..., ensure_ascii=False)` spacing, an isoformat UTC `ts`, a lock per append, a new part
  past 5 MiB), so `Session.iter_records`, `usage_by_model`, `export_markdown` and `latest_session_id` read a Rust
  session unchanged; and opens `keys.enc` (Fernet, PBKDF2-SHA256 600 000 rounds, `keys.salt`) written by
  `aurora.keystore`, asking for the passphrase at most once. Environment variables win over the file, as in Python.
  The OS keyring and saving keys are not ported yet. YAML 1.1 words (`yes`, `on`) are strings here and booleans in
  PyYAML (the same since R498); `config.yaml.example` parses the same. Tests: `cargo test -p aurora-storage` (a `keys.enc` fixture made by
  Python's own code); `tests/test_rust_compat_r482.py` (config and sessions, Python as the oracle).

- **R487 — The Rust core resumes a Python session (R20, R128, R170c, R248) (owner, 2026-11-26).**
  `aurora-rs --continue` picks the session whose freshest log part changed last; `--resume ID` picks one by id and
  refuses an unknown id with exit 2. The history is rebuilt as Python's `Engine.resume_from` does it: flat
  `user`/`assistant` text, same-role neighbours merged, a dangling last prompt dropped, and new turns appended to the
  same log (no fork). Tests: `cargo test -p aurora-storage session`; `tests/test_rust_resume_r487.py` (both Auroras
  resume the same seeded log and send the model the same messages).

- **R488 — The Rust core reads and trusts bootstrap prompts as Python does (R286) (owner, 2026-11-26).**
  `aurora-storage::bootstrap` ports `aurora/bootstrap.py`'s storage half: a project's `.aurora/bootstrap.md` wins over
  `AURORA_HOME/bootstrap.md`, an empty file is skipped, a URL-sourced prompt keeps its URL in the `.source` sidecar,
  saves are atomic, and a project prompt needs trust per exact content in `trusted_bootstraps.json` (byte-identical to
  the file Python writes). Downloading a URL and the startup question belong to the front ends (phase 6). Tests:
  `cargo test -p aurora-storage bootstrap`; `tests/test_rust_bootstrap_r488.py` (each side honours the other's trust).

- **R492 — The Rust core folds history as Python does (R14, R118, R154, R156, R159, R202, R222, R229) (owner, 2026-11-26).**
  `aurora-core::compact` ports `compact.py` (cut only at a user message or a tool-calling assistant message, flatten,
  head-and-tail clip with the marker's length reserved). The agent keeps Python's live gauge: the last request's prompt
  and reply, plus tool output estimated at 4 characters a token, and a resumed history counted the same way. At or
  above `runtime.auto_compact_threshold_pct` (default 80) of the context limit, it folds before a new prompt and,
  mid-turn, at a round boundary before the next request: it asks the current model for a summary (no tools, no system
  prompt) of everything older than `compact_keep_recent_tokens`, falls back to a clipped flatten when that fails, and
  logs the same `compact` record. The context limit is the model's entry in `remote_context_limits.json`, else the
  provider's `context_limit:`, else 128 000; llama.cpp's live `/props` size is not read yet (read since R497; every fold is the core's since R706). Bad numbers in the config
  fall back to the defaults with Python's warning. Tests: `cargo test -p aurora-core compact`;
  `tests/test_rust_compact_r492.py` (fold before the prompt, failed summary, mid-turn fold: same requests, same record).

- **R494 — The Rust core checkpoints approved mutations as Python does (R47, R151, R181, R193, R273, R275, R296, R450) (owner, 2026-11-26).**
  `aurora-storage::rewind` ports the turn-time half of `aurora/rewind.py`. Right before an approved or allowlisted
  gated call runs, the work tree is committed to the same shadow repository (`AURORA_HOME/checkpoints/<sha1(cwd)[:16]>`)
  with the same `[tool] prompt` label, excludes and large-file handling. A call with a `path` snapshots that file's
  bytes into `last-mutation.json`; any other gated call clears it. The home folder and `/` get no checkpoints. Pruning
  every 50 checkpoints and the daily sweep of stale repos are ported too. `/rewind`, `/undo` and `/diff` come with the
  front ends, and Python's versions already work on what the Rust core recorded. Tests: `cargo test -p aurora-storage
  rewind`; `tests/test_rust_rewind_r494.py` (same commits, tree, excludes and snapshot as Python; Python's `undo`
  reverts a Rust write byte for byte; a command clears the file snapshot).

- **R498 — config.yaml's YAML 1.1 booleans read as in PyYAML; deliberate differences listed (review note N3) (owner, 2026-11-26).**
  `serde_yaml_ng` reads YAML 1.2, so an unquoted `yes`/`no`/`on`/`off` used to be a string in Rust and a boolean in
  Python. This mattered: `runtime.sandbox: off` is `False` in Python, which `sandbox.mode_from` turns into `web`
  (boxing on), but Rust read the string and turned the sandbox off. Those words in values are now booleans unless
  quoted. Keys stay strings. `documents/migration/06-DELIBERATE-DIFFERENCES.md` lists every place the Rust core
  differs from Python on purpose (D1–D7), each with the test that pins it. Tests: `cargo test -p aurora-storage
  yaml11`; `tests/test_rust_compat_r482.py::test_config_parses_like_python` (the words added to the compared config).

- **R503 — The nightly run compares both cores every night (review note N5) (owner, 2026-11-26).**
  `tools/nightly/` holds `aurora-nightly.sh` and a systemd user service and timer, 03:30 every night, catching up
  after downtime. It pulls the checked-out branch (`aurora-2` then) (or tests a dirty tree as it is), builds, runs clippy, the Rust tests and the
  full Python suite, whose differential tests run the same fixtures through Python and Rust, then the live tests (R502)
  when `~/.config/aurora-nightly.env` turns them on. One log per night in `~/.cache/aurora-nightly`, kept for 30
  nights, ending `result: PASS|FAIL`; a failed night fails the unit. Test: `tests/test_nightly_r503.py` (the script runs
  each step, records a failing one, and exits non-zero; the timer is daily and persistent).

- **R508 — Aurora 2.0: the Rust loop is the default (phase 7) (owner, 2026-11-26).**
  Every turn runs in `aurora-rs`, which `install.sh` builds (`cargo build --release`) or downloads. The Python loop it
  replaced, the `core: python` opt-out and the fallback are gone (R700). Test: `tests/test_rust_default_r508.py`.
- **R584 — Which core the turns run on is never a guess (owner, 2026-11-27).** The startup header of both front
  ends and `/status` carry a `core` line: `rust · aurora-rs built <date time> · aurora-core/1 · <path>` (the build time, since the crates' own
  version is a placeholder), or `none` with the install hint. It is a warning (yellow) when there is no `aurora-rs`, when
  the binary found is a cargo debug build (several times slower; `./install.sh` builds the release one), when a
  checkout's own build is older than a file under `crates/`, or when the retired `core: python` is still set (R700).
  The nightly (N5) pulls the branch the checkout is on and builds `--release`, the binary `rustcore.binary()` picks
  first. Tests: `tests/test_core_line_r584.py`, `tests/test_rust_default_r508.py`.

## R698 - The model can search past chats

- `session_search` and `session_read` (bundled extension, no approval, refused when not allowed) find and read past
  chats. `runtime.session_recall`: `local` (default; only when every address of the live model's provider is on this
  machine or the local network), `all`, `off` (the tools are not offered). An unknown value is `local`.
- Ranking (`aurora/recall.py`): chats holding every word first; the user's words and the chat's title weigh 3, replies
  1; rare words weigh more; a chat holding at least half the words is listed after, saying which are missing; a word of
  4+ characters found nowhere is corrected by one edit and the answer says so; accents and case are ignored.
- Never returned: the live chat, hidden web chats, tool output, thinking, notes and files put in front of a message,
  bash-mode output, side questions, the bootstrap turn, what a forgetting `/clear` or a web retry dropped. Secrets are
  masked before text is cut. Results say they are data, not instructions.
- Both cores: Python passes the live chat and the permission to the Rust core's extension host in a 0600 file rewritten
  before each turn; a missing or unreadable file refuses. `/search` (R161) is unchanged. Tests: `tests/test_recall_r698.py`,
  `tests/test_rust_recall_r698.py`.

## R700 - The Python agent loop is gone
- **R700 — Turns run on the Rust core only (owner, 2026-12-01).** `agent.run_turn` and everything only it used are
  removed, as are the fallback to it and `runtime.core` / `AURORA_CORE`: a leftover `python` value is ignored and
  named in the `core` line. Without `aurora-rs` (or with one that cannot take the turn) the turn fails with the
  reason and the install hint (headless: one line and exit 1), nothing runs and the prompt is not kept in the history; `install.sh` fails when it can
  neither build nor download the core. The suite and the nightly run once. Earlier requirements that mention
  both cores or `AURORA_CORE` describe the time before this one. Tests: `tests/test_rust_default_r508.py`,
  `tests/test_core_line_r584.py`, `tests/test_nightly_r503.py`.

## R701 - The core is behind an interface
- **R701 — The core can be replaced and the screens know nothing of it (owner, 2026-12-01).** The engine, the front
  ends and `service` reach the agent loop only through `turncore.TurnCore` (a `Protocol` like `Frontend`: `run_turn`, `describe`, `program`); only
  `turncore.py` names the implementation, today `rustcore.py`. The core speaks to the user only through
  `agent.AgentCallbacks` and imports no front end. With R394 (the web page uses `service` only) the layers are: screen,
  `service`/`Frontend`, engine, `TurnCore`, core. Tests: `tests/test_turncore_r701.py` (a turn, `/status` and headless
  on a core that is not Rust), `tests/test_architecture.py`.

## R702 - The version that runs only on Rust is 3.0
- **R702 — 1.x ran the Python loop, 2.x Rust with Python beside it, 3.x runs only on Rust (owner, 2026-12-01).**
  `VERSION_BASELINE.json` says `3.0` from commit 818: the live version is `3.0.<commits since>`. Replaces R582's `2.0`.
  The screens stay in Python behind their interfaces (R701). Test: `tests/test_version_scheme.py`.

## R703 - A broken core cannot hold a turn
- **R703 — A core that hangs or talks nonsense ends the turn (owner, 2026-12-01).** After a cancel, a core silent for
  15 seconds is killed and the turn ends with a notice; time the user spends at a prompt does not count. This holds
  also while the turn is still being sent. A line that is not a message ends the turn instead of being skipped. The
  history is left as it was sent and the next turn starts a new core. Test: `tests/test_core_hang_r703.py`.

## R704 - The approval rules are matched in Rust only
- **R704 — One matcher decides what may run (owner, 2026-12-01).** Allow, deny and session rules are matched and
  stored by the core only. Python keeps reading the two files, listing and pruning rules, and the words of the prompt
  (`rule_scope`). An unreadable denylist refuses every gated call. Python's recorded answers stay as
  `tests/fixtures/policy_r483.json`. Test: `tests/test_rust_policy_r483.py`, and every rule test through `tests/rules.py`.

## R705 - Core messages have a size limit and none is skipped
- **R705 — A message over 256 MiB, or one that cannot be read, ends the turn on either side (owner, 2026-12-01).** The
  core reports an unreadable request, cancels the turn, sends `done` and exits; it used to ignore the line and could
  wait for the lost answer for ever. Tests: `tests/test_core_hang_r703.py`, `crates/aurora-cli/src/coreserve.rs`.

## R706 - The core does every compaction
- **R706 — `/compact`, auto-compact before a prompt and the web page's compaction run in the core (owner, 2026-12-01).**
  Python asks through `TurnCore.compact`; the core cuts, asks the model for the summary and splices; Python writes the
  session. Without a core or a provider nothing is removed and the reason is shown. Esc stops it, with R703's limits.
  Tests: `tests/test_compact_r654.py`, `tests/test_core.py`, `tests/test_rust_compact_r492.py`.

## R707 - One secret scanner, the core's
- **R707 — every secret scan is the core's: prompt, side question, `/commit` diff, past-chat search (owner, 2026-12-01).**
  Python asks through `TurnCore.scan_secrets` and shows the question. If nothing can scan, the text is not sent.
  Tests: `tests/test_rust_secrets_r484.py`.

## R708 - The built-in tools run in the core only
- **R708 — Python no longer has runners for the built-in tools (owner, 2026-12-01).** `aurora/tools.py` keeps the tool
  list, approval and network checks and the shell runner that bash mode and skills use. The old runners are
  `tests/pytools.py`, the reference the Rust tools are compared with. Tests: `tests/test_rust_tools_r489.py`.

## R709 - Checkpoints after a crash; one provider contract
- **R709 — a killed Aurora does not stop later checkpoints (owner, 2026-12-01).** A git lock older than ten minutes is
  removed; a half-created checkpoint repository is completed. Tests: `tests/test_checkpoint_crash_r709.py`. The core and
  the Python provider client read the same stream the same way. Tests: `tests/test_rust_provider_stream_r709.py`.

## R710 - The last Python copies are gone
- **R710 — the patch engine, the web path guard's checks and the approval diff exist in the core only (owner,
  2026-12-01).** Python keeps the flag that it serves the web page. The old code is the tests' reference
  (`tests/pypatch.py`, `pyguard.py`, `pypreview.py`). Tests: `tests/test_rust_web_r500.py`, `tests/test_rust_tools_r489.py`.

## R711 - One secret contract
- **R711 — a scan that failed is never a clean scan, and both scanners answer alike (owner, 2026-12-01).** An answer that
  is not a list of matches inside the text, a scanner that hangs, or one interrupted by Ctrl+C is discarded with its
  process (an answer left in the pipe was taken for the next text's). Token edges are ASCII, colour codes do not hide a
  token, and a private key cut off before its END line is found. Tests: `tests/test_rust_secrets_r711.py`,
  `tests/secret_corpus.py`.

## R712 - The spend limit fails closed
- **R712 — nothing goes on past a spend limit for want of a readable answer (owner, 2026-12-01).** The core stops unless
  the answer is `ok` or `warn`. An unreadable `spend.json` stops under a daily limit and is never replaced; spending that
  cannot be written still counts. `/ask`, `/compact`, `/commit` drafts and "explain" are refused over a limit, and they
  and every compaction summary are counted. `aurora-rs -t` obeys `daily_budget_usd`. Contract:
  `documents/CORE_PROTOCOL.md`. Tests: `tests/test_rust_budget_r712.py`.

## R713 - Protocol conformance
- **R713 — `aurora-core/1` has written states and failure rules, with a suite for each side (owner, 2026-12-01).** A
  request without a text `op` is unreadable; a message the adapter does not know, or a question without its number, ends
  the turn; a question ended by a cancel reports the turn as cancelled. Tests: `tests/test_rust_protocol_server_r713.py`,
  `tests/test_rust_protocol_adapter_r713.py`.

## R714 - What an extension can do to Aurora
- **R714 — an extension host that hangs or floods cannot stop the core (owner, 2026-12-01).** Loading has 45 s, an
  answer 16 MiB. The host has its own process group, killed whole, and ends with the process that started it. What
  extensions can reach is written in `documents/EXTENSIONS.md`. Tests: `tests/test_rust_ext_boundary_r714.py`.

## R715 - Failures halfway
- **R715 — a failure halfway leaves the state before or after it (owner, 2026-12-01).** A record after a torn session
  line is kept. `/rewind` stops when it cannot save the present, and tags it before moving. `/undo` forgets its record
  only once the file is back. Tests: `tests/test_rust_crash_r715.py`.

## R716 - Both provider clients under trouble
- **R716 — the two clients give the same text, usage, failure and number of requests (owner, 2026-12-01).** Cut streams,
  partial tool calls, 429, 4xx, 5xx, timeouts and cancel. Tests: `tests/test_rust_provider_contract_r716.py`.

## R717 - Two headless modes
- **R717 — `aurora -t` is the stable one; `aurora-rs -t` agrees in exit codes, report and safety (owner, 2026-12-01).**
  What the model writes cannot drive the terminal in either. Tests: `tests/test_rust_headless_parity_r717.py`.

## R718 - Storage owners
- **R718 — each stored resource has one documented writer per operation (owner, 2026-12-01).**
  `documents/ARCHITECTURE.md` §5. Tests: `tests/test_rust_crash_r715.py`.

## R720 - Spending that was not reported, or not yet
- **R720 — a reply without usage is estimated, and a request that would pass the limit is not started (owner,
  2026-12-01; extends R712).** The check adds the next prompt at the cache price and side questions under way. Tests:
  `tests/test_rust_spend_estimate_r720.py`.

## R721 - The user's extensions are boxed and timed
- **R721 — the user's extensions run in a host of their own, in the command sandbox where there is one (owner,
  2026-12-01; extends R714).** `runtime.extension_sandbox: false` turns it off; the boxed host gets no provider keys.
  A call has `runtime.extension_timeout` (600 s). A file that hangs while loading is skipped. The front ends never
  import a user extension. Tests: `tests/test_rust_ext_sandbox_r721.py`.

## R722 - The spreadsheet check imports nothing
- **R722 — whether python3 has pandas and openpyxl is looked up, not imported (owner, 2026-12-01).** The core skips the
  check under a front end, which sends its own system prompt. Tests: `tests/test_rust_startup_r722.py`.

## R723 - An extension host starts when it is needed
- **R723 — a host whose tools are known from an earlier start is started by the first call (owner, 2026-12-01; extends
  R714).** Known means the same files, `runtime` settings, interpreter and version. A list with a warning, MCP servers, or
  a user file that mentions `register` is asked for at every start. Tests: `tests/test_rust_startup_r722.py`.

## R724 - httpx loads when a request needs it
- **R724 — starting does not load httpx, and a plain-http probe of localhost or an IP address does without it (owner,
  2026-12-01).** A proxy, https or a host name still uses it. Tests: `tests/test_rust_startup_r722.py`.
