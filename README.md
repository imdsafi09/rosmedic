# rosmedic

Your ROS 2 build or launch fails. rosmedic finds the first cause, fixes the source, **runs the same command again to prove it**, and takes the change back if it did not help.

![A ROS 2 launch fails because of a wrong parameter type. rosmedic finds the cause, shows the one-line fix, asks, and runs the launch again to prove it](https://raw.githubusercontent.com/imdsafi09/rosmedic/main/docs/demo.gif)

*A real run in a small test workspace; only the waits are shortened.* The same for a build error, as text:

```console
$ rosmedic fix -- colcon build
Running: colcon build

1. ✖ robo_base does not declare its dependency on robo_msgs   [confirmed, dependency-undeclared]
   CMakeLists.txt of robo_base uses robo_msgs, but package.xml does not list it. colcon reads only
   package.xml to decide the build order, so it built robo_base before robo_msgs was ready.
   fix         Add <depend>robo_msgs</depend> to package.xml   [rule, safe]

--- a/src/robo_base/package.xml
+++ b/src/robo_base/package.xml
@@ -9,4 +9,5 @@
   <depend>geometry_msgs</depend>
+  <depend>robo_msgs</depend>

Apply this fix and check it? [y/N] y
Checking: colcon build
Fixed: the command now runs without errors
```

## Install

Ubuntu 22.04 or newer with ROS 2:

```bash
wget https://github.com/imdsafi09/rosmedic/releases/download/v0.1.0/rosmedic_0.1.0_all.deb
sudo apt install ./rosmedic_0.1.0_all.deb
```

Or from PyPI: `pipx install rosmedic` (`sudo apt install pipx` first if needed).

Or build the package yourself:

```bash
git clone https://github.com/imdsafi09/rosmedic && cd rosmedic
bash packaging/build_deb.sh && sudo apt install ./dist/rosmedic_*_all.deb
```

## Use

| Command | What it does |
|---|---|
| `rosmedic run -- COMMAND` | runs a command and explains what goes wrong; changes nothing |
| `rosmedic fix -- COMMAND` | runs, fixes, rebuilds, runs again; asks before each change |
| `rosmedic diagnose [LOG or RECORDING ...]` | explains saved logs, log folders and recordings; with no name, the newest build and launch log |
| `rosmedic view [RECORDING]` | writes an RViz2 config and a Foxglove layout for a recording, or for the robot running now |
| `rosmedic undo`, `rosmedic history` | takes back a fix, or lists them |
| `rosmedic doctor` | checks the ROS 2 setup of this computer |

![RViz2 opened with a setup that rosmedic wrote for a running robot](https://raw.githubusercontent.com/imdsafi09/rosmedic/main/docs/rviz.png)

`rosmedic view` chooses the fixed frame and matches the QoS of every topic, so nothing stays empty. Topics with a problem are marked with `!`. The Foxglove layout follows Foxglove's file format but has not been opened in Foxglove yet.

Useful options: `--html report.html` writes a report with a timeline, `--format json` or `sarif` is for CI, `--repeat 5` makes a fix pass five runs for errors that come and go, `--dry-run` shows the fixes only. Exit codes: 0 nothing wrong, 1 errors found or left, 2 rosmedic could not do its work.

## What it recognises

- **Build:** missing or undeclared packages, headers and link targets, undefined references, commands that newer ROS 2 versions removed, compiler typos, message definitions, broken `package.xml`, files that are not installed, stale caches, full memory or disk.
- **Launch:** wrong package, executable or file names, launch file errors, xacro and URDF errors, parameter types and files.
- **Run:** QoS mismatches, missing plugins and controllers, transforms, Python errors, crashes, missing libraries and devices.
- **Recordings** (`.db3`, `.mcap`, also cut-off ones): dropouts, silent or stopped sensors, wrong clocks, missing stamps, separate or unknown coordinate frames.

`rosmedic rules` prints the full list. An error that no rule knows is shown as *unknown*. It is never hidden or guessed at.

## What it may change

- Only source files inside your workspace. Never `install/`, `/opt/ros` or anything outside.
- Every fix is exact text shown as a diff first. `--yes` applies only fixes marked *safe*; the others need `--max-risk review`.
- A fix is kept only if its error is gone and no earlier one appeared. Otherwise the files and the build are put back, also when you press Ctrl-C.
- It never installs packages. It prints the `apt` command.
- The originals stay in `.rosmedic/history` in the workspace.

## Language models (optional)

Off by default; then nothing is sent anywhere. With `--ai`, a model is asked only about errors that no rule can fix.

```bash
rosmedic fix --ai ollama -- colcon build     # offline, with Ollama on this computer
rosmedic fix --ai claude -- colcon build     # online
```

Claude needs the Python SDK (`pip install --user anthropic`; on Ubuntu 24.04 and newer add `--break-system-packages`) and a sign-in:

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

- Passwords, keys, tokens, e-mail addresses, user names and network addresses are removed first. Files such as `.env` and private keys are never sent. `--show-prompt` prints exactly what would be sent.
- The model must quote the log. Quotes that are not in the log are dropped, and so are edits to files it was not shown.
- Its fixes go through the same test: they are run, and taken back if they do not help. They always count as *review*.
- The default model is `claude-opus-5-6`, which needs 30-day data retention in your organization. If it declines a request, the API falls back to another Claude model.

## How well it works

Every number comes from really building and launching a small robot workspace with one planted fault (ROS 2 Lyrical), and every repair was judged by running the workspace again *without* rosmedic.

| Test | Right cause | Repaired | Wrong claims |
|---|---|---|---|
| 31 unseen faults, written after the rules were frozen | 27 of 31 | 8 of 31 | 0 |
| 38 faults used while writing the rules | 38 of 38 | 33 of 38 | 0 |

- The first row is the honest one. The other 23 unseen faults were not repaired and the files were left as they were. For 19 of them the cause was right, for 4 it was wrong or missing.
- "Wrong claim" means that rosmedic said *works now* and it did not.
- Two more unseen faults turned out to be harmless. rosmedic reported nothing for them, which is right.
- On four real Kinova and MoveIt logs from Jazzy, the main cause was right in three. In the fourth, a crash during shutdown was shown as a live fault.
- These mistakes were corrected afterwards, and all cases are now regression tests: see [tests/heldout/FIRST_RUN.txt](https://github.com/imdsafi09/rosmedic/blob/main/tests/heldout/FIRST_RUN.txt) for the original result.
- The language model part was tested against a stand-in server only, so there is no score for it.

## Limits

- Reading `.mcap` files was tested with the `mcap` Python package, not with ROS 2's own reader.
- All fixes were tried on ROS 2 Lyrical (Ubuntu 26.04), but only six of them on Jazzy (Ubuntu 24.04). Diagnosis was also tried on real logs from Jazzy. Humble and Ubuntu 22.04 are not tested.
- A launch counts as healthy if it runs for the given time (`--for`, default 15 s) without errors. Faults that show up later or make no message are not seen.
- rosmedic runs your launch file. If that moves a real robot, the robot moves, once for every check.

## Development

```bash
pip install -e ".[claude,bag,dev]" && pytest
python3 tests/ros/lab.py repair - --jobs 2     # breaks real workspaces, repairs them, checks without rosmedic
```

MIT licence.
