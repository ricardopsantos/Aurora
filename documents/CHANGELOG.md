# Changelog

Aurora's version is `3.0.<commits since the last published release>`. To see
which version you're running, use `aurora --version`. Older releases used
`1.0.<n>` to `1.3.<n>` (the Python loop) and `2.0.<n>` (Rust and Python); the entries below keep the numbers they had. The
numbered requirements are in `CHANGELOG_TECHNICAL.md` (R1 to R293) and in
`REQUIREMENTS.md` with `requirements/` (the newer ones).

## 3.0.19 (2026-12-02)

### Changed
- **Aurora 3.0: the Python agent loop is removed.** Every turn runs in the Rust core
  (`aurora-rs`); `runtime.core: python` and `AURORA_CORE` no longer do
  anything. Without the core a turn fails with the install hint; `install.sh`
  builds it or downloads it. (R700)
- The core sits behind one interface (`aurora/turncore.py`), so it can be
  replaced without touching the screens. (R701)
- A core that hangs after Esc, or sends something unreadable, ends the turn
  instead of holding it. (R703)
- The approval rules are matched in the Rust core only; the Python copy is
  removed. (R704)
- Messages to and from the core have a size limit, and an unreadable one ends
  the turn on either side. (R705)
- Every compaction runs in the Rust core; with no core or no provider `/compact`
  says why and removes nothing. (R706)
- Every secret scan is the Rust core's; a prompt that cannot be scanned is not
  sent. (R707)
- The Python runners of the built-in tools are gone; the core runs them. (R708)
- A killed checkpoint no longer stops every later one in that folder. (R709)
- The unused Python copies of the patch engine, web path guard and approval diff
  are gone. (R710)
- A secret scan that fails or is interrupted never reads as clean; tokens next to
  accents or colour codes, and cut-off private keys, are found. (R711)
- The spend limit stops when it cannot be checked, and covers side questions,
  compaction, commit drafts and `aurora-rs -t`. (R712)
- The core protocol has written failure rules, tested on each side. (R713)
- A hung or flooding extension cannot stop the core, and leaves nothing running. (R714)
- A torn session line no longer swallows the next record; `/rewind` and `/undo`
  survive a failure halfway. (R715)
- `aurora-rs -t` shows no escape codes from the model; the two headless modes and
  the storage owners are documented. (R717, R718)
- Replies cut off before their usage arrives are counted by estimate, and a request
  whose prompt alone would pass the spend limit is not started. (R720)
- Your own extensions run in the command sandbox (Linux; `runtime.extension_sandbox:
  false` turns it off), a call may take 10 minutes (`runtime.extension_timeout`),
  and one that hangs while loading costs its own tools only. (R721)
- Aurora starts faster and uses less memory: no pandas import at start (R722), the
  extension host starts at its first call (R723), and httpx loads only when a
  request needs it. (R724)
- Web page: a reply interrupted by "send now" goes on right after it. (R719)
- **Commands are sandboxed in the terminal too.** `runtime: sandbox:` now
  defaults to `all`, so the model's commands there cannot read your ssh keys or
  credentials (a `git push` over ssh by the model fails in the box). Set
  `sandbox: web` for the old behaviour. Commands you type in bash mode are not
  sandboxed. (R606)

### Added
- The model can search and read past chats (`session_search`, `session_read`),
  by default only while a local model is in use: `runtime: session_recall:`
  `local`, `all` or `off`. (R698)
- An MCP server that dies or times out is restarted once, by the next call.
  (R607)
- Web: moving chats to folders is easier: a drop bar with New folder and Take
  out, folders that open under a held chat, Undo, and a Move to folder menu for
  touch and keyboard. (R637)
- `sandbox: true` on an MCP server runs it inside the sandbox. (R608)
- Web: a clearer Settings screen, with cards and switches. (R638)
- Web: the Commands window has a Context section (usage meter, Compact, Clear,
  auto-compact), and a compact status at its bottom instead of a page of its
  own. (R641 to R644)
- Web: the meter shows what fills the context and where Auto-compact acts, the
  window updates while open, the top bar's meter opens it, and Compact asks
  first. (R648 to R653)

### Fixed
- Web: a turn that ends with the context nearly full no longer wipes the
  conversation; it is summarised, or left alone with a note when Auto-compact is
  off. Compact changes nothing when no summary can be made, and Stop cancels it.
  (R645 to R647)
- Secrets in very large command output are masked again; a checkpoint never
  touches your own Git index; a malformed denylist blocks instead of being
  ignored; plus a dozen smaller fixes. (R657)
- A misbehaving MCP server no longer crashes or hangs a turn; a bad number in
  the config no longer blocks startup; cleared messages stay cleared on resume;
  Ctrl+C in the plain prompt no longer quits Aurora. (R658)
- What changed, Undo and Rewind work when a changed file is not UTF-8. (R659)
- Rust core: Esc stops a running MCP or other extension call, and extension tools keep working afterwards. (R660)
- The web config editor now masks secrets in headers, multi-line values, values with `#`, quoted keys and command arguments. (R661)
- web_fetch asks before reaching a private IPv4 address written inside an IPv6 one. (R662)
- `/context` keeps a turn that auto-compacted midway; manual corrections. (R663)
- The web page refuses secret files whatever the letter case; Esc during a checkpoint no longer runs the call. (R664)
- A retried or edited prompt no longer comes back when a chat is resumed, downloaded or shared. (R665)
- Notes: text typed while another note loads is saved; a deleted note no longer comes back. (R666)
- A long chat redraws after missed updates and says when its start is not shown. (R667)
- Share link: "Done" is the main button, and the dialog says what is shared and until when. (R668)
- Web: dragged text, messages waiting behind a refused token, late answers, double taps and the config editor behave. (R669)
- Web server: a refused or chunked request no longer leaves its body to be read as another request. (R670)
- Web: a share link no longer shows part of an attached file that contains the end-of-file marker. (R671)
- Web: cleaner text from slides, OpenDocument and rich-text attachments. (R672)
- Web: clicking the session id shows it when it cannot be copied. (R673)
- Plan mode and turns with pictures run on the Rust core; switching plan mode on during a turn now holds there. Rebuild `aurora-rs` (`./install.sh`) after updating. (R674)
- Web: searching chats keeps the chat title; the model menu works by keyboard; an offline message stays in view. (R675)
- Web on a phone: tables scroll, the note toolbar is one row, and short screens and opened chat rows keep names readable. (R676)
- Web: plainer approval box, search results and file tabs; a sleeping model is no longer red. (R677)
- Web: a chat opens at its end, and errors are seen even behind a panel, in plain words. (R678)
- Web: the keyboard keeps its place, and a phone's Back button closes what is open. (R679)
- Web: short sideways screens, narrow note editors and the `/v1` page at 320 px fit. (R680)
- Web: red delete buttons, 44 px touch targets, a shorter shared title and one way to write the context size. (R681)
- Web: chat rows show their real age; the chat list says when it cannot load, and folders open at once. (R682)
- Web: Send waits for attachments, refused messages come back, approvals are answered once, and long replies draw faster. (R683)
- Web: notes save without reloading the list, and Copy works while viewing. (R684)
- Web: Files shows loading and errors, thumbnails load as needed, and the offline copy opens properly. (R685)
- Web: better dark-theme contrast, a browser bar that follows the theme, and named dialogs. (R686)
- Web: smaller and fewer downloads, and fixes to uploads, previews and shared chats. (R687)
- Web: the page no longer shows idle while the next reply runs, and retried messages keep saving files where the chat can show them. (R688)
- Web: a resumed chat reads like it did live, and its last reply can be copied, edited or regenerated. (R689)
- Web: Copy chat, the viewer and the prompt count leave out replaced prompts. (R690)
- Web: editing a message keeps your draft, and a new chat or a server restart leaves no leftovers on the page. (R691)
- Web: opening the page while the server is away now opens the right chat once it answers. (R692)
- Web: smoother long code replies, clear messages for files that are too large, and small window fixes. (R693)
- Web: better links and titles in shared chats, and fixes reading Word and PDF files. (R694)
- Web: the offline cache no longer grows with every notes search. (R695)
- Web: layout fixes on phones, tablets and the older pages. (R696)
- Terminal: fixes to menus, drafts, cancelling, `\n` in shell commands and CRLF files in `/nano`. (R697)
- Terminal: bootstrap prompts and tool approvals are shown whole before you agree. (R699)
- Auto-compact with no summary from the model now removes nothing while the
  chat still fits; it cuts older messages short only from 95% full, and says
  so. (R654)
- Web: the Files list no longer shows the wrong tab's files. (R655)
- Web: the Commands window's status stays in view at the bottom. (R656)
- A line injected into a running turn now reaches the model on the Rust core; it
  was dropped. Ctrl+G injects in every terminal (macOS takes Ctrl+Space), and so
  does a click on the "queued" note. (R639, R640)
- A failed turn is never run twice, provider errors inside a stream are shown,
  Rust file writes keep symlinks and modes, and many smaller web fixes. (R636)
- An unquoted `sandbox: off` now turns the sandbox off. (R606)

## 2.0.1 (2026-11-27)

### Fixed
- **The one-line install works again.** `curl ... | bash` stopped right after
  creating `config.yaml`, with no message, because the installer's questions
  read the download instead of the keyboard. It now asks on the terminal, and
  takes the defaults when there is none. (R583)

## 2.0.0 (2026-11-27)

This is Aurora 2.0: the agent loop now runs in Rust. Bash
mode became a real shell, the web version gained notes, memory and chat
links, and the terminal no longer starts on a model you never picked.

### Added

- **Aurora 2.0: a Rust core.** The agent loop (model requests, tools,
  approvals, the sandbox) runs in `aurora-rs` behind the same terminal and
  web screens. Your config, keys, sessions and data folder are unchanged, and
  you can switch back at any time. `install.sh` builds the core when a Rust
  toolchain is installed ([rustup.rs](https://rustup.rs)); without one, Aurora
  runs its Python loop, which does the same. To keep the Python loop anyway,
  set `runtime.core: python` in `config.yaml` (or `AURORA_CORE=python`).
  After `git pull`, run `./install.sh` again (or
  `cargo build --release -p aurora-cli`) to rebuild the core. Checked on Linux
  and macOS. (R478 to R508)
- **`tools:` for MCP servers.** An `mcp_servers:` entry can list the tools
  it exposes, so a server with dozens of tools no longer adds thousands of
  tokens to every request. Unlisted tools cannot be seen or called.
- **A sanity check of your models at start.** Configured models that can't
  work on this machine (an Ollama entry where Ollama isn't installed, a
  server that isn't listening) are named in one line, with why, and the
  model picker won't switch to them. (R580)

### Changed
- **Bash mode is a real shell.** Commands typed after `!` (and the
  model's `run_command`) run in bash instead of `sh`, so `{a,b}`, `[[ ]]`
  and `source` work. Esc-Esc cancels a running command, output appears
  while it runs, a failed command shows `[exit N]`, and `cd foo && make`,
  `cd -`, `export` and activating a virtualenv carry over to the next
  command. Bash mode keeps its own up-arrow history, colours `ls` and `git`
  output, and says when a program needs a real terminal instead of failing
  silently. (R452)
- **One `/copy` command.** `/copy`, `/copy N`, `/copy turn`, `/copy full`,
  `/copy all`, `/copy bash` and `/copy last` replace `/copy-last`,
  `/copy-turn`, `/copy-response` and `/copy-all`, which still work.
  `/copy abc` now says it doesn't understand instead of copying something
  else. (R453)
- **On/off commands agree.** `/multiline on` no longer turns multiline off,
  `/thinking` and `/markdown` accept `on|off` and are remembered, and a bad
  argument shows the usage. (R453)
- **Messages that start with a path** (`/etc/hosts has a bad entry`) are sent
  to the model, in the web version too, instead of being treated as an
  unknown command. (R453)
- **Share links are snapshots.** A shared chat link shows the chat as it was
  when you shared it, without tool output, and expires after 7 days. Share
  again to update it. (R454)
- **The web page is locked down further.** It may only run its own scripts
  and talk to its own server, and too many wrong tokens lock a client out
  for 5 minutes. (R454)
- **The web version starts without a `local` model.** It picks the last
  model you used there, then `local`, then the first model with a key. (R454)
- **The example web service unit is a real sandbox.** It shows Aurora only its
  workspace, its data and its own code, hides the docker socket and makes
  sudo useless, so a script the model writes cannot reach the rest of the
  machine. (R459)
- **The web page names a turn from another device** ("busy on another
  device…"), and a typed `/command` is answered with where to find it on
  the page, or that it is terminal-only. (R458)
- **A note can give Aurora background.** A note's link button copies a link
  that opens Aurora with that note already loaded (names, email addresses,
  workplace, preferences), in a new chat or the one that is open. (R460)
- **A chat has a link.** The address bar shows the open chat (`/?chat=…`);
  opening that link opens the chat again, on any device with access. (R461)
- **Aurora can remember.** Say "remember that…" and Aurora adds it to a
  "Memory" note; load that note with a link and new chats know it. A link can
  now load several notes at once (`/?note=<id>,<id>`). (R462)
- **The screen only claims what was checked.** A backend on a VPN address
  is checked before it is called "ready"; the model picker says `(current)`
  instead of a ✔ next to "unreachable"; a request that never reached the
  model leaves no "thought for 0s"; Ollama gets Ollama advice. (R455)
- **Edits survive whitespace slips.** When the text to replace differs from
  the file only in indentation or spacing, and matches one place, the edit
  is applied and the new text is indented to fit. (R457)
- **A tidier TUI.** `?` shows a short help in three groups; the `/` menu no
  longer covers the input box; the key hints most worth seeing come first;
  the draft size reads `draft N tok`; cancelling `/model` says so. (R455)
- **No model until you pick one.** With no model remembered, the terminal
  starts with none and says "no model selected — /model to pick one" instead
  of quietly using the first entry in `config.yaml`. Piped input, `-t` and
  `--web` keep their defaults. (R578)
- **Advice that fits your machine.** A backend that isn't listening no longer
  gets "start Ollama" where Ollama isn't installed; the configured models that
  answer right now are suggested first. (R579)

### Fixed
- Edits to an existing file work on macOS again; the space reservation that
  needs Linux is skipped there.
- 22 bugs and slow spots found in a review of the Rust core and the web
  version: streamed replies split into many lines were re-scanned per line, a
  timed-out request was sent again, tool calls without an index were merged,
  cancelling a summary kept a half summary, a background job whose child kept
  running never finished, a bad request body to the web server crashed the
  handler, and more. (R557 to R577)

## 1.3.0 (2026-11-05)

The biggest change is a web version of Aurora. The terminal also gained
plan mode, trial runs, spending caps and better ways to work while a turn is
running.

### Added
- **Aurora Lite, the web version.** `aurora --web` serves the same agent as a
  chat page for a desktop or a phone. It has a sidebar of chats with search,
  folders, rename and download as HTML; Markdown notes in Personal, Work and
  Skills tabs that you can send to Aurora as context; file attachments
  (documents, pictures, music and video) with Input and Outputs lists and
  previews; voice input and read aloud; a model menu that can wake a sleeping
  local model, refresh prices and edit the model list as YAML; and light and
  dark themes. It needs a bearer token (`AURORA_WEB_TOKEN`) and starts with
  auto-approve on. See the README for setup. (R353 to R440)
- **Plan mode.** `/plan on` lets Aurora read and search but not change
  anything, so it writes a plan first. (R339)
- **Trial runs.** `/try <task>` runs a task in a throwaway copy of your
  project and lets you apply, discard or keep the result. (R342)
- **Spending caps.** `/budget` sets a limit per session or per day. (R340)
- **Allow for this session.** A new answer at the approval prompt allows a
  call until Aurora exits, without saving a rule. The prompt also shows the
  rule that "always" would save, and `/allowlist audit` and `prune` clean up
  old rules. (R334 to R336)
- **Working while a turn runs.** Enter queues your next message, Ctrl+Enter
  sends it into the running turn, and typing `stop` cancels. (R348 to R351)
- **Generation speed** in tokens per second on the status bar. (R352)
- **JSON output for one-shot runs:** `aurora -t "task" --json`. (R337)
- **Per-machine settings** in `AURORA_HOME/config.local.yaml`, merged over
  the shared config. (R315, R316)
- An "+ add a model…" row in the `/model` picker. (R341)

### Changed
- A local server that unloaded its model shows as "asleep", and Aurora warns
  before the slow first reply. An unreachable backend is explained, with the
  likely cause and what to try. (R295, R343 to R345)
- `web_fetch` returns readable text, and asks before fetching a private or
  local address. (R300, R320, R338)
- The secret scan skips source code and ordinary names, so it flags fewer
  false positives. (R328)
- A model that keeps repeating the same tool call is stopped after three
  rounds. (R350)
- Aurora contains nothing personal and assumes nothing about the machine it
  runs on; the deploy files are templates. (R346, R393)

### Fixed
- Many robustness and safety fixes from audits and deep dives, including
  edits that keep a file's inode, command output that keeps both its start
  and its end, and a keyring that never answers no longer freezing Aurora.
  See `requirements/` for the full list.

## 1.2.57 (2026-09-29)

A big polish-and-safety release: a full audit of the largest files, a
responsiveness pass on the terminal UI, and a tightening of what Aurora
will do without asking you.

### Added
- **`/sessions`** lists past session ids, and **`/export [id]`** exports any
  past session by id or prefix — no `/resume` needed first.
- **`/auto-approve on|off`** skips the approval prompt when you want a fully
  hands-off run.
- **Plain-Markdown `SKILL.md` doc skills** can now be run by Aurora.
- **`/model` warns you** when the entry you picked will fail (dead
  endpoint, missing key) instead of letting you find out on the next turn.
- **You can type while a turn is running** — your draft no longer has to
  wait for the reply to finish.

### Changed
- **The UI is much snappier.** Bare Esc fires in 50ms instead of ~1s, chat
  frames render from a line cache (63ms → 7.6ms at 10,000 lines), and the
  input box stops growing at 8 rows.
- **Safer approvals.** "Always allow" no longer extends to risky forms such
  as `sed -i`, `git -c`, `tar`, `rsync` or `uv run`; the prompt now shows
  the working directory and background flag; control and bidirectional
  characters are shown literally so nothing can be hidden in a command.
- **Safer web access.** `web_fetch` asks before contacting private hosts or
  sending query strings, re-checks every redirect hop, and refuses hosts
  that change address between approval and fetch.
- **Trust before bootstrap.** A project's bootstrap prompt only runs after
  you trust that exact content.
- **Checkpoints are cheaper and more careful**: files over 50MB and `$HOME`
  are never snapshotted, and nested repos are no longer wrongly claimed.
- Dead endpoints are backed off for 120s rather than re-probed every round;
  an oversized resumed history is folded before the first request.
- `pip install` no longer ships a stale, months-old copy of the app.

### Fixed
- Edits keep CRLF line endings; `edit_file` refuses an empty search string;
  `apply_patch` anchors on whole lines only.
- `/copy-last` copied one reply out of a multi-round turn; choosing
  "explain" at the approval prompt threw the explanation away.
- Stray characters leaking into the input after mouse movement; Esc now
  cancels an accidental "Quit Aurora?" menu and a running command.
- `/commit` secret-scans the diff it sends and no longer breaks on
  non-UTF-8 files; secret scanning also detects OpenRouter keys.
- Background jobs are pruned once finished; `find_files` honours cancel
  and has a deadline; rotated session files no longer show as phantom
  sessions; a sleeping local server shows "asleep" instead of a schema
  alarm.
- Malformed tool arguments and a secret-stopped write no longer leave the
  conversation history in a state that breaks the next request.
- A mistyped key-store passphrase and MCP tool-name collisions are handled
  cleanly.

## 1.2.42 (2026-08-26)

A hardening release — two review passes went through the codebase looking
for the same class of mistake in more than one place: data written without
protection against a crash mid-write, and safety checks that could be
stepped around by a name they didn't expect.

### Changed
- **Version numbering.** The patch number is now commits *since the last
  deploy*, not a running total since the project began. `1.1.351` was the
  last release under the old scheme; this release is `1.2.42` — 42 commits
  landed since then.

### Fixed
- **Several places could lose or corrupt data on a crash, kill, or full
  disk mid-write.** The bootstrap prompt, the undo snapshot marker, and —
  most importantly — the model's own file edits (`write_file`, `edit_file`,
  `apply_patch`) were written in a way that could leave a truncated or
  empty file behind if the write was interrupted. All of these now write
  atomically, matching the protection `/undo` already had.
- **A dangerous-command check could be bypassed by a versioned interpreter
  name.** Approving a harmless `python3.11 -c "print(1)"` could silently
  auto-approve any future `python3.11 -c "<anything>"` — `python3` alone was
  checked, not `python3.11`. Versioned interpreter names are now recognized
  the same as the bare name.
- **A linting fallback could write files into your project with no approval
  prompt.** Linting without `ruff` installed left `__pycache__` files behind
  as a side effect of a supposedly read-only check; it now does the same
  check without spawning a process or touching disk.
- **A named extension tool with a missing handler was silently unusable.**
  The model could burn its whole reply retrying a tool that always answered
  "unknown tool" — now that tool is dropped instead of advertised.
- **MCP servers could have modules injected via environment variables**
  Aurora didn't strip (`PYTHONPATH` and several interpreter-specific
  variants) — closing a gap next to the checks already in place for other
  loader variables.
- An unbounded background prompt fetch and an oversized undo-snapshot read
  were also fixed; see `CHANGELOG_TECHNICAL.md` (R220–R243) for the full
  list.

## 1.1.350 (2026-08-25)

### Fixed
- **The TUI's approval prompts (`git`/`shell`/secret-write confirmations)
  could crash instead of showing up.** Dismissing one of these menus a
  certain way threw an error rather than answering safely, which meant an
  approval gate could stop responding right when it mattered.

## 1.1.348 (2026-08-13)

Mostly a hardening release. A long review pass went through every module
looking for the same kinds of mistake in more than one place, and most of what
it found is invisible until the day it isn't: money reported wrongly, a file
restored as an empty file, an approval rule that didn't cover what you thought
it covered. If you use Aurora daily, the cost figures and `/undo` are the two
you'll notice.

### Added
- **Opening `/model` refreshes its prices in the background.** The picker's
  `$x/$y per M` figures came from whatever was last written to
  `remote_context_limits.json` (by `/model add`, or by the model calling the
  `refresh_model_prices` tool), so a price OpenRouter had since changed was
  shown — and charged against — as if it were current. The catalog is now
  re-pulled off-thread while the menu is up, and the rows are relabelled in
  place if the answer arrives before you pick. Rate-limited to once a day per
  model, skipped entirely when the network isn't reachable, and silent on
  failure: offline, opening `/model` looks exactly as it did before.

- **Menu rows can be clicked**, not just navigated with `↑/↓` and Enter — the
  `/model` picker, the Esc-Esc confirms, and the copy picker. A click selects
  that row outright, matching the status bar's buttons, which have been
  clickable for a while. The hint now reads `Enter/click select`.


Prompted by pairing Aurora with the `agentic_context_mcp` server: with the
built-in `.agentic_context` integration gone (1.1.304), MCP is the only route
to it, so the client's failure modes matter more. Full detail in
`CHANGELOG_TECHNICAL.md` under R187.

### Fixed

**Costs were wrong — by a lot.**
- **The `$` figure counted cached input at full price.** Every prompt token
  was billed as fresh, but on a tool-heavy turn Aurora re-sends the whole
  conversation each round and your provider serves most of it from its prompt
  cache at a fraction of the rate. On one real day's session the status bar
  read **$32.50 against an actual OpenRouter charge of $4.74**. Cache hits are
  now priced properly and the figure reconciles to the cent.
- **`/cost` and `/context` disagreed with the status bar** about the same
  session — the same numbers, ~7x apart, both on screen. Every place that
  shows a price now uses one shared calculation. Historical figures move
  *down* as a result: they now report what those sessions actually cost.

**Your files and your keys.**
- **`/undo` could destroy the file it was restoring.** Any file that wasn't
  valid UTF-8 — a latin-1 source file, anything binary — came back with its
  undecodable bytes replaced, and Aurora reported success. Under a non-UTF-8
  locale (`LANG=C`, common in CI and minimal containers) it was worse: the
  restore truncated the file and *then* failed, leaving it empty. Snapshots
  are now byte-exact and the write is atomic.
- **One mistyped key-store passphrase erased every stored API key.** Adding a
  key while getting the passphrase wrong silently replaced the whole encrypted
  store with just the new key, re-encrypted under the typo, and said
  "stored". Aurora now refuses and writes nothing. It also stops asking you to
  *"Choose a key-store passphrase"* when one already exists — the wording that
  invited the typo.
- **Aurora couldn't start under `LANG=C` if your config had a non-ASCII
  character** — an em dash in a model description was enough, and `/model add`
  writes those itself. `/export` hit the same wall and left a 0-byte file.

**Approval and safety.**
- **A file rule could be escaped.** "Always allow" on `~/project/*` also
  approved `~/project/../../etc/passwd`, and a symlink inside the directory
  pointing outside it. Writes anywhere on disk, no prompt. Both closed.
- **Terminal escape sequences reached your terminal.** A model reply or
  command output containing a clipboard-hijack sequence was filtered in the
  full-screen TUI but not in `--classic`, not in the reasoning stream, and not
  in what `/copy-all` and `/export` handed you. All four now filtered.
- **Ctrl+D at an approval prompt killed the session** with a traceback,
  mid-turn, instead of cancelling. It now stops the agent — never approves.
  The same fix covers piped input running out.

**Crashes and runaway resources.**
- **A runaway command could exhaust memory.** `run_command` buffered
  everything a command printed; a command like `yes` reached ~12GB inside a
  six-second timeout. Output is now capped while still letting the command
  finish. An MCP server sending one very long line could do the same.
- **A corrupt `allowlist.yaml` killed the turn.** It now asks for approval on
  everything until you fix it, matching what a corrupt denylist already did.
- **Tracebacks replaced with explanations** for things you can actually fix:
  a YAML typo in `config.yaml`, an `AURORA_HOME` that points at a file or
  isn't writable, and starting with no model configured (which also crashed a
  background thread).
- **`aurora --classic` ignored piped input entirely.** It's documented as the
  mode for pipes and CI, and `echo "..." | aurora --classic` exited 0 having
  done nothing at all. It runs the turn now.
- **A failing status bar went silent**, quietly dropping to the word "aurora"
  with no clue why. It now marks itself and records the error once.

### Performance
- **Long sessions no longer slow down as the transcript grows.** Every new
  block of output re-scanned the entire transcript; a session with 12k blocks
  spent **96 seconds** on that bookkeeping, now 1.4. Streaming speed is
  unchanged.

### Changed
- `/autocompact` rejects values that would break it. `0` made it fold your
  history every single turn; anything above `100` silently disabled it while
  still reporting "ON". Out-of-range values in `config.yaml` are corrected
  with a warning rather than obeyed — or, previously, crashing at startup.
- The `agentic-context` example in `config.yaml.example` now pins the
  instance path as an argument and sets `timeout: 45`.
- **One misbehaving MCP server no longer costs you every other server's
  tools.** A server returning a tool with no name made *all* `mcp_*` tools
  disappear, warning only `mcp_extension.py failed to register: KeyError:
  'name'` — which didn't say whose fault it was. Bad tool entries are now
  skipped individually and reported against the server that sent them.
- **A repeated `name:` in `mcp_servers:` leaked a background process** that
  stayed alive for the whole session. The duplicate is now refused with a
  clear warning — its tools were unreachable anyway, since the name prefixes
  every tool as `mcp_<name>_<tool>`.
- **`timeout:` on an `mcp_servers:` entry now works** (and is documented). It
  was accepted by the client but never read from config, leaving a fixed 15s
  ceiling — and crossing it kills the server *permanently* for the session,
  with no reconnect. That collided with `agentic_context_mcp`, which allows
  its own scripts 30s, so a slow context operation could take the server down
  with no way to raise the limit. Invalid values warn and fall back instead of
  producing a ceiling that kills everything.
- **A single malformed extension file no longer stops Aurora from starting.**
  An extension whose `SPEC` wasn't a list of objects crashed startup outright
  with a traceback; it's now skipped with a warning, and the rest of your
  extensions still load. A spec with no name is also skipped rather than
  offered to the model as an uncallable tool.

- **A chatty-but-stuck MCP server could hang a turn indefinitely.** A server
  that keeps sending progress notifications but never the actual reply now
  hits an absolute ceiling (8x its `timeout`) instead of blocking forever.
- Closing an MCP server no longer leaves a zombie process behind when the
  child ignores SIGTERM, and its pipes are now closed rather than waiting on
  garbage collection.
- A server that answers the handshake with a **different MCP protocol
  version** now says so in the warnings instead of looking identical to one
  that agreed. Recorded only — the server is still used.

## 1.1.304 (2026-07-29)

### Removed
- The built-in `.agentic_context` integration (`context.py`, `memory.py`):
  system-prompt bootstrap of AGENTS.md/the three INDEX.md/`[CORE]` docs,
  `open_context_doc`, `/remember`, and `/agentic_report` (plus its TUI
  status-bar link) are gone. Replaced by the `agentic_context_mcp` MCP
  server, which exposes the same operations (`read_rules`, `list_index`,
  `read_doc`, `write_memory`, `stats`, plus tagging/promotion the built-in
  version never had) as regular approval-gated MCP tools instead of
  hardcoded Aurora code — see `config.yaml`'s `mcp_servers:`. `/bootstrap`
  (the saved free-text first-turn prompt) is unaffected.

## 1.1.303 (2026-07-27)

### Added
- `/nano <file>`, a built-in text editor: open, edit, save, close, with line
  numbers, a cursor position/"modified" indicator, and click-to-open for any
  filename mentioned in bash-mode output. Restricted to plain text-ish files
  (`.txt/.md/.json/.yml/.yaml/.xml/.sh`, ≤1MB) and never auto-creates a
  missing file. Closing a dirty file now asks once before discarding your
  edits.
- Extensions: drop a small Python file into your extensions folder and its
  tools become callable by the model — see `/extensions` for what's loaded,
  and `/extensions new <name>` to scaffold a starting template. Bundled with
  Aurora out of the box: an MCP client (connect to any Model Context
  Protocol server listed in `config.yaml`), `lint_check` (runs `ruff` on a
  Python file, or a syntax-only check if `ruff` isn't installed),
  `refresh_model_prices` (re-pulls context size/pricing for every configured
  OpenRouter model in one batch), `find_files` (find files by name pattern,
  the filename counterpart to `grep`), and `web_search`/`web_fetch`. Every
  extension-provided tool call still goes through the approval gate — an
  extension is never silently trusted.
- A denylist alongside the existing allowlist: at any approval prompt,
  "Always DENY this" blocks a command or path permanently without asking
  again, and `/denylist` shows what's blocked.
- `apply_patch`: apply a multi-hunk unified diff to a file in one atomic,
  one-approval call instead of several separate edits, each needing its own
  approval. All hunks apply, or none do — the file is never left
  half-patched.
- `wait_until`: repeatedly runs a shell command until it succeeds or times
  out, approved once for the whole call — for "wait until the server is
  listening" instead of guessing a `sleep` duration. It can also run a
  follow-up command (`then`) once the wait succeeds, in the same approval.
- `/commit [message]`: stages, drafts a commit message in your repo's own
  style (or uses the one you give it), shows you the diff and message for
  review, and commits — without leaving Aurora. Never stages anything
  without asking first.
- `/diff` shows exactly what your last turn changed on disk, including a
  brand-new file.
- `/undo`, a precision revert: undoes just the last file change (in the
  project or anywhere else on disk), rather than resetting the whole
  project the way `/rewind` does. Always shows the actual diff of what
  would be reverted before asking to confirm. A status-bar button offers it
  once something has changed.
- `/search <text>` finds a past session by what was actually said or done in
  it, not just by date — useful once you have more sessions than `/resume`'s
  recent list shows.
- `/fallback on|off`: if a model/provider is down or rate-limited mid-turn,
  automatically retry the same request on the next configured model instead
  of just failing. Off by default.
- Auto-compact: once a session's context usage gets high, older history is
  automatically folded into a summary — including, now, mid-turn, so a
  single tool-heavy turn that would otherwise blow the context window can
  shrink itself and keep going instead of dying with a context-limit error.
  On by default at 80% usage; `/autocompact off` disables it, and
  `/compact` still folds everything manually at any time.
- Syntax highlighting inside rendered code fences for Python, JavaScript/
  TypeScript, bash, Go, Rust, and Ruby (keywords, strings, numbers).
- `/<command> help` (or `/<command> man`) prints a full explanation of any
  command — not just its one-line autocomplete blurb.
- The status bar's `$` price is now clickable (→ `/cost`), and a single
  `copy` button replaces the previous four separate copy buttons, opening a
  menu (copy last reply, copy the whole session, copy the session id, copy
  a selection). A small `⤵N` counter shows how many times the session has
  auto-compacted, clickable to compact again.
- A secret detected in a shell command or tool output can now be viewed with
  the token itself masked (`v` at the challenge prompt), instead of only
  full-reveal-or-nothing.
- Session logs now rotate once they pass 5MB instead of growing as one
  ever-larger file — nothing is deleted, `/cost`, `/search`, and `/resume`
  all still see every record.
- `/context`'s per-turn view now also shows: a live "at this rate, ~N more
  turns until context fills" projection with an estimated cost, a per-model
  cost breakdown for sessions that used more than one model, and a visible
  drop to zero right after `/clear`/`/reset`.
- The status-bar mode label (`prompt mode`/`bash mode`) is now clickable to
  toggle modes; double-clicking the prompt selects the whole draft; bash
  mode now Tab-completes file paths (including for `cd`) and `cd` persists
  across bash-mode commands; `clear`/`cls` in bash mode now clears the
  actual on-screen scrollback rather than dumping raw escape codes into the
  transcript.
- `/model`'s picker now shows each model's last-seen response latency when
  known, and no longer blocks the picker on a live probe of a possibly-dead
  local server.

### Changed
- "Copy last" now includes the prompt that started the turn, not just the
  thinking and the reply, with a clearer visual separator between them.
- `/cost` no longer repeats its explainer footer on every call, and now
  states your current session's own cost alongside the all-sessions total
  so the two numbers visibly reconcile instead of just looking like they
  disagree. `/cost <id>` is now an alias for `/context <id>`.
- `/context`'s per-turn line uses plain, coloured, uppercase labels
  (`IN:`/`OUT:`/`TOOLS:`/`CACHE:`) instead of emoji, states units, and no
  longer implies growth where a figure is actually a multi-round sum.
- `/think` is removed — the TUI's existing click-to-expand on any "thought
  for Ns" row already does the same thing, for any past turn, not just the
  latest. Classic (non-TUI) sessions lose the ability to review past
  reasoning after the fact as a result.
- The model manager integration is removed — it required a `model-manager:` config
  block nobody had configured. Aurora's local-model support is unaffected.
- `/model` add/remove, prompt caching, per-session `/cost`, concurrent
  read-only tool calls, and a 429 rate limit getting its own automatic
  retry (previously covered) are joined by: connection retries now notify
  you and jitter their delay, and a 429 retry now honours the server's own
  requested wait time (capped) and can be cancelled instead of blocking for
  up to 30 seconds.
- Shadow checkpoints (what `/rewind` and `/undo` restore from) and the chat
  scrollback are both bounded now, so a long-running project or a long
  session no longer grows either one without limit.

### Fixed
- **A serious approval bypass**: an "always allow" rule for a safe,
  read-only command (like `ls` or `cat`) could be silently reused to
  auto-run a chained destructive command (`ls && rm -rf ~`, and several
  other shell-operator forms) with no approval prompt at all. Fixed — a
  compound command now always requires an exact, whole-command match.
  Relatedly, "always allow" on a destructive command like `rm -rf` or `dd`
  no longer generalizes to a different, more dangerous target than the one
  you actually approved.
- A backspace on a selected (double-clicked) draft in the prompt deleted
  only one character instead of the whole selection.
- MCP servers no longer inherit Aurora's own environment variables (so a
  misconfigured or compromised server can't read your provider API keys),
  can no longer have loader/interpreter environment variables injected into
  them via a typo'd config, and a failing MCP server now reports why
  (its own error output), instead of just "connection closed" or "timed
  out". A hung or wedged MCP server no longer leaks its process, and a
  large request to one is no longer silently truncated.
- A crafted URL or terminal escape sequence in fetched content, bash
  output, or a model's own reply could no longer smuggle a hidden terminal
  command (e.g. a clipboard hijack) into what gets displayed or copied —
  these sequences are now stripped.
- The first-ever fetch of a `/bootstrap set <url>` now shows a preview and
  asks for confirmation before it's saved, rather than trusting it sight
  unseen.
- Several turn-ending edge cases (a cancelled turn, an approval denial, an
  interrupted round, hitting the iteration cap, a secret-detection stop) no
  longer leave incorrect or missing session-log records — previously some
  of these could log a "skipped" placeholder as if it were the model's real
  answer, undercount tool calls in `/context`, or (rarer) leave the session
  history in a shape that made the *next* message to certain models fail.
  `--continue` also no longer restores two consecutive user messages from a
  turn that crashed mid-flight.
- Secret detection now also scans a model's own reply text and the new
  content written by `write_file`/`edit_file`/`apply_patch`, not just your
  prompt and tool output — closing two paths where a credential could reach
  the model/provider with no notice or chance to redact.
- Several TUI/menu edge cases fixed: a menu opened while an Esc-Esc confirm
  was already open could permanently freeze the session; a stray Esc could
  silently swallow the next message you typed; an out-of-range digit press
  during a menu could leak into the hidden input; opening the help overlay
  and `/nano` at the same time could leave help stuck open; Esc in bash
  mode with a path-completion popup open now closes the popup instead of
  arming "leave bash mode".
- `/undo` itself went through several corrections in quick succession after
  a real incident: an early version could, in one specific case, silently
  revert an unrelated, already-sealed piece of work instead of the file you
  meant. It's since been rebuilt to only ever act on the change your last
  action actually made, to show you a real diff before confirming, and to
  work correctly on files outside the project directory too.
- A crash killed between two file saves (config, allowlist/denylist rules,
  etc.) could previously leave that file empty or half-written on the next
  start; writes to these files are now atomic.
- A hung/silent subprocess (bash-mode command, `grep`, an MCP server) is now
  reliably caught by its timeout instead of occasionally blocking far past
  it; a heavily-chattered stderr no longer causes `grep` to falsely report
  a timeout.
- `run_command` no longer crashes on non-UTF-8 command output, and a
  misbehaving extension returning something other than text no longer kills
  the whole turn.
- Assorted smaller fixes: `cd` with spaces in bash mode; a chat crash right
  after a bash command; the approval gate now tells you when `/rewind`
  can't undo a write that landed outside the checkpointed project (or in a
  git-ignored path inside it); a corrupt denylist file now blocks tool use
  instead of silently letting everything through; a bare `models:` line in
  `config.yaml` no longer crashes startup; `aurora wipe` now also clears
  MCP-server credentials from the keyring.

### Performance
- Fixed a case where the context/cost status-bar numbers could sit stale
  for the entire duration of a long, tool-heavy turn instead of updating as
  it ran.
- The "copy all"/"copy whole session" action now runs off the UI thread, so
  clicking it on a large session no longer freezes the app.
- A text-merging routine used while streaming output was quadratic in the
  size of the text; it's now linear, saving real time on every frame of
  every turn.
- Old checkpoints are now pruned periodically instead of growing forever —
  verified to shrink a real project's checkpoint storage by roughly a
  third with no loss of `/rewind`'s recent history.

## 1.0.182 (2026-07-23)

### Added
- `/model add <openrouter-url-or-id>` (R80): paste an OpenRouter model page
  URL and Aurora appends the model to config.yaml, fetches its context
  size/pricing/description from the OpenRouter catalog, prompts for the key
  if it isn't stored yet, and switches to it. OpenRouter-only for now. A
  model the catalog doesn't list is refused at the add ("not found on
  OpenRouter"), not discovered broken on the first send; an unreachable
  catalog adds it unverified with a warning.
- `/model remove <url-or-name>` (R81): drop a configured model (any
  provider) from config.yaml; removing the current one falls back to the
  first remaining model with a usable key.
- `bootstrap.example.md` (R83): a recommended start prompt that orients
  Aurora in the project at boot — install with
  `/bootstrap set bootstrap.example.md`. The README/site hero image now
  shows it.
- Full-screen TUI status bar now shows live input/output token counts during
  a turn and a final token tag after the response.
- TUI now persists full tracebacks of uncaught event-loop exceptions to
  `$AURORA_HOME/tui_crash.log` for easier debugging behind the alternate screen.
- `Frontend.on_usage()` callback so providers can report per-request token usage.
- Prompt caching (R91): the system prompt is sent as a `cache_control`
  breakpoint, so a long bootstrap preamble isn't re-billed on every tool
  iteration of every turn — where a multi-step task quietly spends most of
  its money. On for remote models, off for the local one (llama.cpp caches
  its own prefix), `runtime.prompt_cache` / `/cache on|off` to control.
  Cache hits come back in the usage stats and are reported by /cost.
- `/cost [all]` (R92): per-model turns/tokens/$ for this session or every
  session on the machine — a pure read over the session logs, so it works
  on sessions that ended weeks ago. An upper bound, not an invoice.
- `todo_write` tool + `/todo` (R93): on multi-step work the model keeps its
  own task list instead of drifting three tools deep — the structural
  counterpart to the loop nudge and iteration cap, which are only brakes.
  `runtime.todo_tool` turns it off.
- Read-only tool calls in a round (reads/greps/fetches) now run
  concurrently (R94) — approvals, secret challenges, transcript order and
  history are unchanged, only the waiting overlaps. `runtime.parallel_tools`
  turns it off.
- `read_file` takes an optional `offset`/`limit` line range (R90b) — the
  truncation notice already told the model to "read a specific range", but
  there was no parameter to do it with.
- `run_command` takes an optional `cwd` and honours `runtime.timeout`
  instead of a hardcoded 300s; `edit_file` takes `replace_all` (R90f).
- `apply_patch` (R97): apply a multi-hunk unified diff to a file in one
  atomic, one-approval call, instead of several separate `edit_file` calls
  each needing its own unique anchor. Hunks are matched by their surrounding
  text, not the diff's own line numbers, so a slightly stale patch still
  applies correctly; the approval prompt always shows the real computed
  result, never the raw diff text.
- `wait_until` (R100): repeatedly run a shell command until it succeeds or a
  timeout passes, approved once for the whole call — for "wait until the
  dev server is listening" instead of guessing a `sleep` duration.
- `/commit [message]` (R101): stage, draft a commit message from the diff
  with the current model (style-matched to your recent commits), review,
  and commit — without leaving Aurora. Never stages anything without
  asking first; an explicit message skips drafting entirely.
- A 429 rate limit now gets its own backoff-and-retry (R99) instead of
  failing the turn immediately — a shared free-tier quota often clears in
  a few seconds, and Aurora now just waits instead of asking you to.

### Fixed
- TUI status-bar token-tag crash (`TypeError: object of type 'int' has no
  len()`).
- `tests/test_rewind.py` import failure — `tests/` is now an importable package
  via `tests/__init__.py`.
- Select-menu and challenge-prompt layout edge cases (narrow-terminal clipping
  and input-line height glitches).
- The first Esc of the double-tap gesture now shows its "Esc again to …"
  status-bar hint (R78a — documented since R62, never rendered).
- A provider error during the malformed-tool-call retry no longer leaves the
  corrective nudge in history as a stray user message (R78b).
- `/redact` appears in `/`-autocomplete again (R78c).
- `read_file` reads only the returned head of a file instead of slurping the
  whole file into memory first (R78d).
- Drag-select in the TUI copied lines offset by the top pad on a short
  transcript (R79a).
- A write/edit approval aimed at a binary or unreadable file no longer
  crashes the turn building its diff preview (R79b).
- One garbled SSE line from a provider no longer kills the whole stream
  (R79c).
- `web_fetch` streams with a 2MB cap instead of downloading unbounded
  bodies into memory (R79d); `/resume`'s session listing streams logs
  instead of reading each one whole (R79e).

- `grep` searches with extended regex (`-E`) instead of BRE (R90b) —
  a model's `(foo|bar)`/`a+` patterns used to match nothing SILENTLY, which
  reads as "the code isn't there".
- The context folder is found by its CONTENTS everywhere, walking up from
  the cwd (R90c): the bootstrap still hardcoded `.agentic_context` and only
  looked in the cwd, so a differently-named folder was found by `/remember`
  but never bootstrapped, and running Aurora from a subdirectory
  bootstrapped nothing. `/agentic_report`'s autocomplete/`/help` gate also
  keyed on the Aurora checkout instead of your project.
- The context gauge no longer overstates usage on multi-tool turns (R90d) —
  it summed every iteration's output, but each earlier reply is already
  inside the next round's prompt. Cost accounting is unchanged.
- `secrets.scan` is linear again on match-dense text (R90e) — overlap
  tracking was O(matches²) on the worker thread, on by default.
- The engine/UI architecture guard now catches relative imports (R90a); it
  had been passing while `engine.py` imported `ui.estimate_tokens`, which
  pulled prompt_toolkit into the engine half. Those token helpers moved to
  `aurora/tokens.py`.
- Session logs stream on resume/export instead of being read whole (R90f);
  a resumed session's context gauge is restored instead of reading 0.
- Requirements reconciled with the code: R15 (Anthropic prompt caching)
  retired — it died with the Anthropic provider (R74a) and nothing
  implemented it; R13's footer description rewritten to the OpenAI-compat
  reality.

- Race fixes (R82): a status-bar endpoint probe can no longer redirect an
  in-flight request's retries; the per-endpoint HTTP client pool is
  lock-guarded; Happy-Eyeballs winner selection is atomic (no leaked
  socket when both address families connect near-simultaneously); sending
  with no model configured notifies instead of erroring through a blank
  provider.

- Up/down arrow in the TUI's input line only recalls command history from a
  genuinely empty prompt now (R98) — navigating within a multi-line draft no
  longer risks jumping into history just because the cursor lands back on
  the first or last line.
- `grep` no longer buffers a search's entire output in memory before
  truncating it (R96m) — an over-broad pattern over a large tree could
  exhaust memory well within the timeout; output is now bounded as it
  streams in, and the process is stopped the moment enough has arrived.
- The approval diff for a replace-all edit now shows every line that will
  actually change, not a fixed count of one (R95a).
- `grep` reports a real error (bad regex, missing directory) as an error
  instead of silently saying "no matches" (R95b) — the model was concluding
  code didn't exist rather than fixing its own broken pattern.
- `run_command` kills the whole process group on timeout, not just the
  shell (R95c) — a timed-out build or dev server no longer keeps running
  in the background for the rest of the session.
- Secret detection now catches the most common `.env` shape — a bare
  `API_KEY=`/`SECRET=`/`TOKEN=`/`PASSWORD=` line with no name prefix — which
  previously matched nothing (R95d).
- `read_file`'s byte cap is honoured while streaming a ranged read, not
  just checked at the end (R95f) — a huge file opened with `offset` no
  longer accumulates the whole remainder in memory first.
- "Always allow" file rules now match regardless of `~` vs. absolute-path
  spelling (R95g).
- The context-limit gauge and endpoint health checks no longer force an
  extra network round trip on every tool iteration of a turn (R95h/R95i) —
  the status bar's live numbers never block the UI on a socket.
- A turn that produced nothing (a provider error, an interrupt) no longer
  gets logged as if it had (R95e) — it was inflating `/cost`'s turn counts
  with answers that never happened.
- The TUI's live "thinking…" clock only re-renders the transcript once a
  second, instead of on every keystroke, mouse move, and status update
  (R95j).

### Performance
A full audit of the render path, the tool loop, and the provider layer
(R96a–m) found and fixed several real bottlenecks, all measured before and
after:
- The `/command` autocomplete no longer touches the filesystem on every
  keystroke (23× faster) — it used to walk the skills directory and read
  every skill file in full on each character typed.
- The chat transcript now renders in time independent of session length —
  previously a long session got measurably slower to render with every
  message, since the whole transcript was re-flattened on every frame.
- Drag-select-to-copy no longer rebuilds the whole transcript on every
  mouse-move during a drag.
- Secret redaction (38× faster on dense text) and the `/cost` log scan
  (up to 3× faster) both had unnecessary full-text rescans removed.
- A redundant background thread in the TUI's turn-handling was removed —
  it existed only to support a Ctrl+C path that could never actually fire
  in the full-screen UI.
- The "always allow" allowlist no longer re-parses the same command rule
  on every single tool call in a turn.
- Two rare concurrency bugs were fixed: a duplicate background probe under
  a race, and a leaked network connection when two threads raced to open
  the same endpoint.
- Two further ideas — shrinking a render buffer size, and restructuring how
  streamed text accumulates — were investigated and deliberately NOT
  applied, having been measured to make things worse under realistic
  conditions rather than better.

### Changed
- Draft token estimate in the TUI status bar is now shown inline with context
  usage.
- Docs reconciled with the code (R78f): `/max` marked removed, Esc-in-menu
  behavior corrected, stale module/test listings refreshed, a corrupted
  AURORA.md heading restored.

## 1.0 — first stable release (2026-07-15)

The first versioned release. Aurora is a micro terminal coding agent: a
tool loop (read/write/edit/run/search) with an approval gate in front of
every write or command, running against a local llama.cpp server or
OpenRouter.

**Highlights:**
- Full-screen TUI with a pinned prompt, live status bar (model, context
  used, cost), and a classic inline REPL fallback for pipes/CI.
- Steer instead of deny-and-redo: at any approval prompt, drop a comment
  and Aurora folds it into the same request instead of a flat no.
- Every prompt and tool output scanned for secrets before it's sent or
  logged — redact, allow, or stop.
- Sessions are durably logged and resumable; checkpoints let you
  `/rewind` any approved change.
- One model picker for local (free) and OpenRouter (paid, with live
  pricing) models, click-to-open from the status bar.

**Removed this release:** the Anthropic provider (OpenRouter-compatible
models only, for now), the `/max-wait` time-based challenge, and the
startup logo.
