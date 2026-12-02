# Aurora 3.1: plan

Goal (owner, 2026-12-01): the main core features run in Rust, each with one
implementation. Sessions, screens, configuration and costs stay in Python, and
the core stays behind `turncore.TurnCore`.

| Phase | Content | State |
|---|---|---|
| 1 | Protocol: a hung core, an unreadable message (R703); size limits and lost answers (R705) | done |
| 2 | Remove the Python copies no turn uses: approval checks (R704), tool runners. Tests move to the Rust code first, then the copy goes. Bash mode, skills and MCP keep what they use | done (R704, R708, R710) |
| 3 | The core scans the prompt for secrets and owns every compaction (R706); Python asks the question and writes the session | done (R706, R707) |
| 4 | Shared tests for both provider clients (R709); compaction summaries are the core's requests (R706). Explain, commit draft and side questions stay on the Python client, which bridged providers need anyway: they can come while a turn waits, and moving them removes no code | done |
| 5 | Checkpoint tests for crashes (R709); optimize only what is measured | done |

Not planned: budgets in the core (Python owns the costs and the daily ledger,
and the core already stops when told to), and a new extension permission system
(no concrete need yet).
