# Aurora

<img src="images/base_logo.png" alt="Aurora logo" width="120" align="right">

Aurora is a micro terminal coding agent. It talks to OpenRouter, a local
llama.cpp server or a local Ollama server, and has a tool loop, approval
prompts, session logs and MCP servers (set in `config.yaml` under
`mcp_servers:`).

> A micro terminal coding agent, small enough to read and complete enough to
> use every day. Named after my beautiful two-year-old daughter Aurora,
> always with her hair bow.

![Aurora after boot: the bootstrap brief (rules read, context indexes clean), live token counts, and the /model picker](images/aurora.png)

## Contents

- [Quick orientation](#quick-orientation)
- [Install](#install-macos-or-linux)
- [Keys](#keys)
- [Run](#run)
- [Web version](#web-version-aurora-lite)
- [Daily use](#daily-use)
- [Layout](#layout)
- [Tests](#tests)
- [Other documents](#other-documents)

## Quick orientation

Save a bootstrap prompt once and Aurora offers to run it every time it
starts, so each session begins already knowing the project. A good default
is in [`documents/bootstrap.example.md`](documents/bootstrap.example.md);
[documents/FEATURES.md](documents/FEATURES.md#session-bootstrap) explains how
to set it up.

In short, Aurora:

- scans every prompt and tool output for secrets before it reaches the model
  or a log;
- shows a preview of every write, edit or command and asks before running it,
  and takes a shadow git snapshot first, so `/rewind` can undo any step;
- has one `/model` menu for OpenRouter and a local llama.cpp or Ollama server;
  you add a model by pasting its URL;
- runs read-only tool calls in parallel, works with the backend's prompt
  caching, and shows the cost and cache hits of every turn (`/cost`,
  `/context`);
- runs as a full-screen TUI with streaming Markdown, collapsible thinking
  blocks and mouse support;
- can resume, export and `/compact` sessions;
- loads extensions from plain `.py` files (an MCP client and a lint checker
  are included).

[documents/FEATURES.md](documents/FEATURES.md) has the full details, the
screenshots and the reasons behind each feature.

## Install (macOS or Linux)

The easiest way is one line, from any folder:

```bash
curl -fsSL https://raw.githubusercontent.com/ricardopsantos/Aurora/main/bootstrap-install.sh | bash
```

It clones into `~/Aurora` (change it with `AURORA_DIR=/path ...`) and runs
`install.sh`. On a first install it also offers to set up an API key if you
don't have one yet. To do it by hand:

```bash
git clone https://github.com/ricardopsantos/Aurora.git Aurora
cd Aurora && ./install.sh     # asks for the data folder (default ~/.aurora)
                               # the first run also creates config.yaml from
                               # config.yaml.example if you don't have one,
                               # and offers to set up an API key if none is set
```

The agent loop (model requests, tools, approvals, the sandbox)
runs in Rust (`aurora-rs`), behind the same Python screens. `install.sh` builds
it when a Rust toolchain is installed ([rustup.rs](https://rustup.rs)); without
one, it downloads the prebuilt core for Linux or macOS from the GitHub release
and checks its SHA-256. With neither it stops and says so: there is no other
loop (R700). The startup header and `/status` show a `core` line (`rust ·
aurora-rs built <date> · …`); it turns yellow when the core is missing, is a
slow debug build, or is older than the Rust sources.

To update, run `git pull`, then `./.venv/bin/pip install -e . -q` if the
dependencies changed, and `cargo build --release -p aurora-cli` to
rebuild the core. `config.yaml` holds providers, models and endpoints.
Some checkouts commit a shared one and others ignore it as machine-specific;
either way, `./install.sh` creates it from `config.yaml.example` if it's
missing. Keys are never stored in the config. They live in environment
variables or the OS keyring, set with `aurora key set`.

## Keys

```bash
aurora key set                    # LLAMA_API_KEY (default)
aurora key set OPENROUTER_API_KEY  # openrouter.ai/keys
aurora key status                 # is a key set, and where from?
```

Without an OpenRouter key Aurora still works, but you can't use the paid
remote models; pick your local model with `/model`. A local llama.cpp or
Ollama server needs no key either (see the `ollama:` entry, `type: ollama`,
in `config.yaml.example`). The full key table, `key_fetch:` and `aurora wipe`
are in [documents/KEYS.md](documents/KEYS.md).

## Run

```bash
aurora                # start in the current project (knows nothing until you /bootstrap)
aurora --continue     # resume the last session
aurora --resume ID    # resume a specific session
aurora --classic      # inline REPL instead of the full-screen TUI
aurora -t "task"      # one-shot, no prompts; exit 0 ok / 1 incomplete / 2 usage error (see --man)
aurora my-config.yaml # alternate config
aurora --man          # full man-style manual
aurora --version      # print the version
```

## Web version (Aurora Lite)

The same agent runs in a browser, on a desktop or a phone.

![Aurora Lite in a desktop browser: chats, Notes, Files and search in the sidebar, a finished turn on the local model](images/Features/aurora.web.chat.png)

### Start it

```bash
export AURORA_WEB_TOKEN=$(openssl rand -hex 16)   # required; paste it into the page once
aurora --web                                      # http://127.0.0.1:9592
```

Options: `--bind ADDR`, `--port N`, `--workspace DIR` (default: the current
folder). Keep the loopback bind and put a TLS proxy in front. The page can
run tools, so read [SECURITY.md](SECURITY.md) first.

### What you get

- A sidebar of chats with search, rename, delete and drag-and-drop folders.
  You can download any chat as one HTML file.
- Markdown notes in Personal, Work and Skills tabs, with tickable `- [ ]`
  tasks. Type `#` in the message box to send a note to Aurora.
- Attach or drop files, including music and video up to 200 MB, and browse
  them under Input and Outputs with a preview.
- A Commands menu to resume a session, see the diff of the last turn, or
  undo it.
- Tap the model name to switch models, refresh prices or edit the model list.
  Aurora checks the list before saving and keeps the last 5 versions.
- A meter shows how full the context is and what fills it. Compact or clear
  from the Commands window.
- Each write and command asks yes, no or stop before it runs. Turn on
  auto-approve in Settings > Chat to run them without asking (the denylist
  and the command sandbox still apply).
- Commands run in a sandbox (bubblewrap on Linux, `sandbox-exec` on
  macOS) that can write only the workspace and cannot see ssh keys,
  credentials or Aurora's own keys. See SECURITY.md.

### Three layouts

| URL | Style |
|---|---|
| `/` | Chat (default, like Open WebUI) |
| `/paper` | One narrow column with a menu drawer |
| `/v1` | The original desktop layout |

### Running it as a service

There is an example unit in `deploy/aurora-web.service.example`. After an
update, run `deploy/restart-web.sh`, or `deploy/install-hooks.sh` to restart
on every pull.

Optional extras switch themselves off when something is missing. Voice input
needs `ffmpeg` and a whisper server at `AURORA_WEB_STT_URL`. Skill folders
and MCP servers come only from your own `config.yaml`.

Details and requirement numbers are in [REQUIREMENTS.md](REQUIREMENTS.md).

## Daily use

[documents/COMMANDS.md](documents/COMMANDS.md) has the full command table,
the status bar layout and the rule for the Esc key (press it twice).

| Input | Action |
|---|---|
| plain text | talk to the model; writes and commands ask first |
| `/model` | switch between OpenRouter and local models |
| `/cost` · `/context [id]` | spend across all sessions · this session's cost tree |
| `/compact` · `/clear` · `/reset` | summarize and continue · start fresh · full reset |
| `/rewind [id]` | list or restore a checkpoint taken before an edit |
| `/resume` · `/search <text>` | pick a past session · find one by its content |
| Esc (twice) | cancel, leave a mode or quit |
| `?` or `/help` | open the help menu |

## Layout

The engine (state, providers, tools, agent loop) and the UI (a
prompt_toolkit REPL) are kept apart. The only contract between them is the
`Frontend` protocol in `aurora/frontend.py`, and `tests/test_architecture.py`
enforces the boundary. To swap the UI (HTML, websocket), implement
`Frontend`; the engine doesn't change. The full write-up is in
[documents/ARCHITECTURE.md](documents/ARCHITECTURE.md).

The agent loop, built-in tools, approval rules, secret scanning and compaction
are the Rust workspace in `crates/` (`aurora-rs`). The Python front ends drive it over the protocol in
[documents/CORE_PROTOCOL.md](documents/CORE_PROTOCOL.md).

## Tests

```bash
./.venv/bin/python -m pytest -q                      # needs aurora-rs (./install.sh)
cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace
```

Run both before a change lands; the nightly does the same.
If a test changes your real `~/.aurora/allowlist.yaml` or `denylist.yaml`, the
run fails with `tests changed the real ~/.aurora`. Give every test its own
`AURORA_HOME`; the guard watches only those two files.

## Other documents

The rest of the documentation is in [documents/](documents/):

- [CHANGELOG_TECHNICAL.md](documents/CHANGELOG_TECHNICAL.md): the original
  spec, with requirements R1 to R293, the build plan and the test plan. It's
  kept as a record.
- [ARCHITECTURE.md](documents/ARCHITECTURE.md): how it's built. The
  engine/UI boundary, module map, data flow, threads and storage.
- [FEATURES.md](documents/FEATURES.md): every feature in detail, with
  screenshots.
- [COMMANDS.md](documents/COMMANDS.md): the full command table, the status
  bar and the Esc rule.
- [KEYS.md](documents/KEYS.md): the full key table and `key_fetch:`.
- [LOCAL_MODEL_NOTES.md](documents/LOCAL_MODEL_NOTES.md): using a local
  llama.cpp server.
- [EXTENSIONS.md](documents/EXTENSIONS.md): writing a `.py` tool extension.
- [MCP_SERVERS.md](documents/MCP_SERVERS.md): adding MCP servers to
  `config.yaml`.
- [CORE_PROTOCOL.md](documents/CORE_PROTOCOL.md): the protocol between the
  Python front ends and the Rust core (`aurora-rs`).
- [EXTENSIONS_PROTOCOL.md](documents/EXTENSIONS_PROTOCOL.md): running `.py`
  extensions behind a process boundary.
- [REQUIREMENTS_OVERVIEW.md](documents/REQUIREMENTS_OVERVIEW.md): a short
  map of the requirement groups.
- [CHANGELOG.md](documents/CHANGELOG.md): release notes for people.
- [bootstrap.example.md](documents/bootstrap.example.md): the default
  bootstrap prompt.
- [migration/](documents/migration/00-MASTER-PLAN.md): the plan that moved the
  agent loop to Rust, the feature-parity table and the data-compatibility
  rules.

At the repo root, [SECURITY.md](SECURITY.md) covers the web page's threat
model, [CONTRIBUTING.md](CONTRIBUTING.md) how to send a change, and
[CREDITS.md](CREDITS.md) the services Aurora talks to.

At the repo root, [REQUIREMENTS.md](REQUIREMENTS.md) and the files under
[requirements/](requirements/) hold the current requirements (up to R710) as
testable rules. New requirements go there.

The README, the requirements and `ARCHITECTURE.md` must match the code. Any change in behaviour ships with its doc update in the same commit.

## Credits

The services Aurora talks to: [CREDITS.md](CREDITS.md).

## AI disclosure

Parts of this project were written with the assistance of AI coding agents
(Claude Code). All changes are reviewed by the maintainer, who is responsible
for the code. This is the single place that fact is disclosed; it is
deliberately kept out of the commit history.
