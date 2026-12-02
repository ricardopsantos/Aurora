# Aurora — Requirements

Testable behavioral rules, one per numbered entry, in the same `R<n>` numbering
already used throughout the codebase's comments and commit messages. This
file didn't exist before R223 — earlier requirements live only as code
comments and commit history; new ones from here on get an entry too.

**Before adding one, take the next number from `git log` (the command below),
never from this file alone and never from a code grep.**
`documents/CHANGELOG_TECHNICAL.md` stops at R293 and is kept as a record.
Both of the obvious shortcuts are wrong, and both were tried here on
2026-08-26 and produced collisions:

- *This file* documented only R223 while R220–R228 were already allocated.
- *A code grep* misses any requirement whose fix left no `R<n>` string in the
  source. R224 (Ollama remote-API status) and R225 (mdrender trailing
  newline) are real, committed requirements with no marker in any `.py`.

`git log --format=%s | grep -oE 'R[0-9]+' | sort -t R -k2 -n | tail -1` is
the reliable high-water mark, because every requirement lands in a commit
whose subject names it. R227 and R228 (in `requirements/`) were back-filled from their
code comments after such a collision.

## Where each requirement lives

This file is the index. The requirements themselves are split by area into
`requirements/`, five files at most. **Numbers are global and never change
when an entry moves**: code, tests and commits cite them. To find one, grep
for its number under `requirements/`. A new requirement takes the next free
number and goes into the file whose area matches its main behaviour. Add its number to the
list below too, so the index stays complete.

| File | Area | Entries (top-level; a batch counts once) |
|---|---|---|
| [`requirements/providers.md`](requirements/providers.md) | Provider configuration, endpoints, keys, model picker, context limits, fallbacks, idle-unloaded servers. | 23 |
| [`requirements/tools-and-approvals.md`](requirements/tools-and-approvals.md) | Model tools (edit, patch, run_command, web_fetch, find_files), approval gates, interpreters, extensions, MCP, git/commit. | 74 |
| [`requirements/tui-and-commands.md`](requirements/tui-and-commands.md) | The terminal UI, Esc/cancel behaviour, slash commands, clipboard, input box, one-shot mode, the web page (Aurora Lite), versions, install and releases. | 198 |
| [`requirements/sessions-and-storage.md`](requirements/sessions-and-storage.md) | Session records, checkpoints and the shadow repo, atomic writes, compaction, history. | 25 |
| [`requirements/performance-robustness.md`](requirements/performance-robustness.md) | Bounded work, background jobs, frame cost, dead endpoints, review passes and audit fix batches. | 20 |

## Number → file

- **Providers & models** (`providers.md`): R223, R228, R233, R267, R278, R295, R315, R316, R297, R307, R308, R325, R326, R341, R343, R344, R345, R480, R497, R502, R504, R505, R506
- **Tools, edits & approvals** (`tools-and-approvals.md`): R606, R607, R608, R227, R230, R231, R236, R238, R239, R242, R243, R244, R245, R247, R262, R265, R268, R269, R270, R271, R273, R277, R281, R282, R283, R284, R285, R287, R292, R309, R310, R319, R320, R321, R322, R323, R324, R327, R328, R329, R334, R335, R336, R338, R339, R340, R350, R447, R448, R449, R450, R457, R459, R466, R469, R473, R474, R475, R476, R477, R481, R483, R484, R485, R486, R489, R490, R491, R495, R496, R499, R500, R501, R507, R511, R512, R605, R610, R611
- **TUI & commands** (`tui-and-commands.md`): R235, R253, R254, R255, R256, R258, R259, R260, R261, R263, R264, R272, R279, R288, R311, R312, R313, R314, R317, R318, R330, R331, R332, R333, R337, R342, R347, R348, R349, R351, R352, R353, R354, R355, R356, R357, R358, R359, R360, R361, R362, R363, R364, R365, R366, R367, R368, R369, R370, R371, R372, R373, R374, R375, R376, R377, R378, R379, R380, R381, R382, R383, R384, R385, R386, R387, R388, R389, R390, R391, R392, R394, R395, R396, R397, R398, R399, R400, R401, R402, R403, R404, R405, R406, R407, R408, R409, R410, R411, R413, R414, R415, R416, R417, R418, R419, R420, R421, R422, R423, R424, R425, R426, R427, R428, R429, R430, R431, R432, R433, R434, R435, R436, R437, R438, R439, R440, R441, R442, R443, R444, R445, R451, R452, R453, R454, R455, R456, R458, R460, R461, R462, R463, R464, R467, R468, R470, R471, R472, R482, R493, R582, R583, R585, R597, R598, R599, R600, R601, R602, R603, R604, R609, R612, R613, R614, R615, R616, R617, R618, R619, R620, R621, R622, R623, R624, R625, R626, R627, R628, R629, R630, R631, R632, R633, R634, R635, R636, R637, R638, R639, R640, R641, R642, R643, R644, R645, R646, R647, R648, R649, R650, R651, R652, R653, R654, R655, R656, R657, R658, R659, R660, R661, R662, R663, R664, R665, R666, R667, R668, R669, R670, R671, R672, R673, R674, R675, R676, R677, R678, R679, R680, R681, R682, R683, R684, R685, R686, R687, R688, R689, R690, R691, R692, R693, R694, R695, R696, R697, R699, R719
- **Sessions, checkpoints & storage** (`sessions-and-storage.md`): R229, R232, R234, R237, R240, R241, R274, R275, R276, R280, R286, R291, R296, R479, R487, R488, R492, R494, R498, R503, R508, R584, R698, R700, R701, R702, R711, R712, R713, R714, R715, R716, R717, R718, R720, R721, R722, R723, R724, R703, R704, R705, R706, R707, R708, R709, R710
- **Performance & robustness** (`performance-robustness.md`): R246, R257, R266, R289, R290, R293, R294, R298, R299, R300, R301, R302, R303, R304, R305, R306, R346, R393, R446, R465, R478, R509, R510, R513, R514, R515, R516, R517, R518, R519, R520, R521, R522, R523, R524, R525, R526, R527, R528, R529, R530, R531, R532, R533, R534, R535, R536, R537, R538, R539, R540, R541, R542, R543, R544, R545, R546, R547, R548, R549, R550, R551, R552, R553, R554, R555, R556, R557, R558, R559, R560, R561, R562, R563, R564, R565, R566, R567, R568, R569, R570, R571, R572, R573, R574, R575, R576, R577, R578, R579, R580, R581, R586, R587, R588, R589, R590, R591, R592, R593, R594, R595, R596

## Dev run script (2026-11-09)

- **buildAndRun.sh (2026-11-09).** The repo root has `buildAndRun.sh`: it installs what is missing and runs the app from the repo in the foreground on the shared dev/test port **9700**, bound to 127.0.0.1. Port 9700 is reserved for tests and development on every machine and no deployed app may use it. It works on all machines, keeps its venv and dev data in `~/.cache/buildAndRun/<app>` (never live data, never the repo), refuses to start if the port is taken, and `stop` / `reset` / `--help` exist. Verified by starting each script and getting an HTTP answer on :9700.
