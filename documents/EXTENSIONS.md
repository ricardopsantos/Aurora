# Aurora extensions

Drop a `.py` file into `~/.aurora/extensions/` and its tools become available
to the model. There's no new API to learn: an extension uses the same `SPEC`
and `RUNNERS` shape as Aurora's bundled extensions
(`aurora/extensions_bundled/`).

## The simplest extension

```python
# ~/.aurora/extensions/datetime_tool.py
from datetime import datetime, timezone

SPEC = [{
    "name": "current_datetime",
    "description": "Get the current date and time (UTC).",
    "parameters": {"type": "object", "properties": {}},
}]

def current_datetime(**_):
    return datetime.now(timezone.utc).isoformat()

RUNNERS = {"current_datetime": current_datetime}
```

That's the whole file. Restart Aurora and the model can call
`current_datetime`.

`SPEC` is a list of tool definitions: name, description and JSON-schema
parameters, the same shape as every built-in tool. `RUNNERS` maps each tool
name to the function that runs it. Aurora calls a runner with its arguments
as keywords (`fn(**args)`), and the runner must return a string. If something
goes wrong, raise an exception. Aurora turns it into a `[tool error: ...]`
result for the model, and the turn carries on.

## Two ways to register tools

Static (the example above): module-level `SPEC` and `RUNNERS`. Use this when
the tool doesn't depend on `config.yaml` or the running session. It's fixed
when the file is imported.

Dynamic: a module-level function

```python
def register(engine):
    ...
    return spec_list, runners_dict
```

Use this when the set of tools depends on the config. The bundled MCP
extension (below) is the example: which tools exist depends on what's listed
under `mcp_servers:`.

One file can have both a static `SPEC`/`RUNNERS` and a `register()`
function. Aurora merges them.

## Where extensions live

- `AURORA_HOME/extensions/*.py` holds yours. They're global, so every project
  sees the same set. Project-local extensions (`.aurora/extensions/`) aren't
  supported, because a repository could plant code there without you
  installing it; they would need a trust prompt first, like the bootstrap
  prompt's "run it?" question.
- `aurora/extensions_bundled/*.py` holds the ones that ship with Aurora.
  They load the same way as yours; only the folder is different.

Both folders are flat: one file per extension, no subfolders and no
manifest. That covers the simple case (one tool, no dependencies), and none
of the bundled extensions needs more. An extension that needs several files
or its own dependencies would need a different layout.

## Loading

Aurora finds extensions once per session, when the `Engine` is created, not
on every turn. This matters for dynamic extensions: the MCP extension starts
a child process for each configured server, and that should happen once.

A file that fails to import, or a `register()` that raises, is skipped and
the session carries on. The error is added as a plain string to
`engine.extension_warnings` and printed once at startup. Extension code never
prints anything itself, because it runs on the engine side, which does no
terminal output.

### In a turn (the Rust core)

The Rust core doesn't import Python. It starts `python -m aurora.exthost`
once, when the core starts, and calls the extensions' tools through it
([EXTENSIONS_PROTOCOL.md](EXTENSIONS_PROTOCOL.md)). The bundled and your own
extensions load this way unchanged, with two differences:

- `register(engine)` gets a stand-in with only `cfg` (the parsed
  `config.yaml`) and `runtime` (`cfg["runtime"]`). An extension that reads
  anything else from the engine does not work.
- What an extension prints during a call goes to stderr, not the screen.

The host runs on Aurora's own Python (`AURORA_PYTHON` overrides it). If it
can't start, the session has no extension tools and a warning says why; the
turn still runs.

## Security

Extensions can run any code: only install ones you trust. On Linux, with
bubblewrap and `runtime.sandbox: all`, the ones in `~/.aurora/extensions/` run
in the command sandbox, in a process of their own (R721).
`runtime.extension_sandbox: false` turns that off. Without it, and always on
macOS, for `runtime.sandbox: web` or `off`, and for Aurora's bundled extensions,
they run with your own permissions.

What that means for a file in `~/.aurora/extensions/` (R714):

| | |
|---|---|
| Identity and trust | The file's presence in the folder is the trust. No signature, no list, no permission asked when it loads. A project's folder is never searched. |
| Files, network, subprocesses | In the sandbox: the machine read-only, the workspace writable, secret folders and `AURORA_HOME` hidden (the extensions' own folder is readable), network unless `sandbox_network: false`. Unsandboxed: everything you can reach. |
| Environment | Aurora's, so any key kept in an environment variable. In the sandbox the ones `providers` names as keys are left out. |
| Credentials | In the sandbox: the config without `providers` and `mcp_servers`, no key store, no keyring. Unsandboxed: the parsed config, the key store and the keyring. |
| Other extensions | Yours share one process, apart from the bundled ones: one can read or change another. The first to define a tool name keeps it; a built-in tool cannot be replaced. |
| The core | Separate process; only protocol lines cross. What a tool prints never reaches the protocol. |
| Approval | A tool runs without asking, except `mcp_*` and some `web_fetch` calls. |
| Time | Loading: 20 s a file, 38 s together; one that hangs is skipped with a warning and the rest load. One that also holds Python's interpreter lock costs all of yours, after 45 s, never the bundled ones. A call has `runtime.extension_timeout` seconds (600; 0 is none; more when an MCP server's own `timeout` is longer); then, or on Stop, it is cancelled, and the host killed if it goes on. |
| Start | At the first call, when the tools are known from an earlier start: `AURORA_HOME/cache/extension-tools/`, by file, size and time (R723). A file that mentions `register`, a warning, or an MCP server means at every start. Other code that runs at import may not run. |
| Memory and CPU | No limit, except 16 MiB for an answer. |
| A crash | The call is an error, the next call starts a new host. |
| Aurora killed | The host and what it started end within 10 s, unless an extension holds Python's interpreter lock. |

An MCP server is a separate process with a filtered environment: only the variables it
names, and never a loader variable. Its tools always ask; a hang, a flood or
bad messages cost that server only. `sandbox: true` boxes it.
Tests: `tests/test_rust_ext_boundary_r714.py`, `tests/test_rust_ext_sandbox_r721.py`, `tests/test_mcp.py`.

## Bundled extensions

Aurora ships five extensions in `aurora/extensions_bundled/`: the MCP client,
web search and fetch, past chats, price refresh, and the lint checker.

### MCP client

A client for the [Model Context Protocol](https://modelcontextprotocol.io)
(MCP), in `aurora/extensions_bundled/mcp_extension.py` and `aurora/mcp.py`.

Configure servers in `config.yaml`:

```yaml
mcp_servers:
  - name: filesystem
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/allow"]
  - name: github
    command: npx
    args: ["-y", "@modelcontextprotocol/server-github"]
    env: {GITHUB_PERSONAL_ACCESS_TOKEN: GITHUB_TOKEN}
```

- Only the stdio transport is supported. Aurora starts each server as a
  child process and talks newline-delimited JSON-RPC 2.0 over its stdin and
  stdout, as the MCP spec describes. Remote SSE and HTTP servers aren't
  supported.
- Aurora finds each server's tools with the `initialize` and `tools/list`
  handshake and shows them to the model as `mcp_<server>_<tool>`. The prefix
  stops two servers from clashing on a tool name.
- `env` maps a variable the server expects to an Aurora key name (as in
  `aurora key set <name>`). Aurora resolves it through the same chain as
  every other key (environment, OS keyring, encrypted file), so credentials
  never sit in plain text in `config.yaml`. This happens at startup without
  asking anything; if a credential is missing, that server will probably
  report its own login error, and Aurora won't hang waiting for input.
- A server that is misconfigured or crashes doesn't affect the others or
  Aurora. The problem is added to `engine.extension_warnings` (starting with
  `mcp: ...`) and the other servers still load.
- Aurora stops the server processes when it exits.
- A server that times out or exits is restarted once per session, by the next
  call to one of its tools. The failed call is not repeated. (R607)
- `sandbox: true` on a server runs it inside the command sandbox (see
  SECURITY.md): the workspace is writable, secrets are hidden. Where no sandbox
  works, that server is not started. (R608)

#### Every MCP tool call asks first

MCP has no reliable "this tool is read-only" flag like Aurora's built-in
tools have. Aurora's safety model is that writes ask first: every
`write_file`, `edit_file`, `run_command` and `apply_patch` shows a preview
and asks. Trusting an MCP server blindly would undo that, so every `mcp_*`
call asks, and there is no "trusted server" setting. The check in
`tools.needs_approval()` matches the prefix, because the tool names aren't
known until each server's handshake finishes. You can still pick "always
allow" for a specific tool at the approval prompt, as you would for a
`run_command` pattern; without a rule, Aurora asks.

### Price refresh

`refresh_model_prices`, in
`aurora/extensions_bundled/price_refresh_extension.py`. It fetches the price
and context size from OpenRouter's public catalog for every
`provider: openrouter` entry under `models:` in `config.yaml`. `/model add`
does this for one model when you add it; this tool does it for all of them.
The local model is skipped, since it has no OpenRouter listing or price. A
configured model that is no longer in the catalog is reported as skipped,
not as an error.

Opening `/model` also refreshes prices in the background, at most once a day
per model. Use this tool to force a refresh now, or to see the result in the
chat. The model calls it when asked; it doesn't run by itself.

### Web search and fetch

`web_search(query, max_results=5)` and `web_fetch(url)`, in
`aurora/extensions_bundled/web_extension.py`. Search uses
[`ddgs`](https://pypi.org/project/ddgs/) (DuckDuckGo, no API key needed).
Fetch uses `httpx` and turns the page into readable text.

Both are read-only, so they don't ask for approval, with one exception:
`web_fetch` asks before fetching a private or local address. It decides what
counts as private the same way at the prompt and at fetch time, and it
refuses an address that only turns private after approval (DNS rebinding).

Two limits keep a hostile or very large page under control. The body is
streamed and cut off at 2 MB, so a huge response never fills memory, and the
extracted text is trimmed to 20,000 characters with a `[truncated]` marker.
If `ddgs` isn't installed, `web_search` returns
`[web_search unavailable: ddgs not installed]` and the turn carries on.

These tools use `register(engine)` instead of a static `SPEC`/`RUNNERS`,
because they follow `runtime.web_search`. With it off they add nothing, so
the model never sees a tool it isn't allowed to use. A static extension
always loads, which would make `web_search: false` do nothing.

### Past chats

`session_search(query)` and `session_read(id)`, in
`aurora/extensions_bundled/recall_extension.py`, let the model look up what was
said in earlier chats. Read-only, no approval. Only your messages and the
replies are searched: never tool output, thinking, notes, bash-mode output, the
open chat, chats deleted on the web page, or what `/clear` dropped. Secrets are
masked. What the model reads becomes part of the current chat, so a later switch
to a remote model sends it there.

`runtime.session_recall`: `local` (default) answers only while the model runs on
this machine or the local network, `all` with any model, `off` removes the tools.
A standalone `aurora-rs` run has no live session to check and refuses.

### Lint checker

`lint_check(path)`, in `aurora/extensions_bundled/lint_extension.py`. The
model can call it after writing or editing a `.py` file to catch bugs, unused
imports and style problems before you see them.

- Python only. There is no LSP client and no parser for other languages.
- If [`ruff`](https://docs.astral.sh/ruff/) is on `$PATH`, it runs a real
  lint. If not, it falls back to a syntax-only check with Python's own
  `py_compile`, and says so, so a weaker check never passes as a full lint.
- It uses a static `SPEC`/`RUNNERS`, like the `current_datetime` example,
  with a subprocess behind it.

It's a tool the model chooses to call, not an automatic step. Its
description says "call this after writing or editing a .py file", and the
model decides, as with `web_search` or `grep`. Running it after every write
would need lifecycle hooks, which extensions don't have (see below).

## Not supported yet

- Lifecycle hooks. An extension can only register tools; it can't react to
  events such as "before a tool call" or "session started".
- Custom `/commands` or key bindings from an extension.
- Custom TUI rendering.
- Project-local extensions and a trust prompt for them.
- MCP over remote SSE or HTTP; only stdio works.
