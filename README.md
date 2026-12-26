English | [繁體中文](README.zh-TW.md)

# Process Log Analyzer

![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue)
![Version 0.3.0](https://img.shields.io/badge/version-0.3.0-informational)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

A single-file Python tool (GUI + CLI) that turns the process log of an automated test/prober tool into cycle-time breakdowns, wait analysis, anomaly lists, and A/B comparisons.

Such logs are hard to read by eye: several background processes write at the same time, their lines interleave, polling loops flood the file with thousands of near-identical lines, and most `FAILED` lines are not errors at all. Process Log Analyzer separates the processes, computes how long every step really took, and answers practical questions:

- How long is one die cycle, and is the time spent scanning, moving axes, or waiting for the prober/tester?
- Which step or subprocess costs the most time, and which single execution was unusually slow?
- After a hardware or recipe change, did the tool get faster or slower, and in which step?
- Of the thousands of `FAILED` lines, which few are worth a look?
- Across many wafers, which one was slow, and is the tool drifting?

The tool only reads log files. It does not connect to any equipment and never modifies the input.

> Note: the GUI, the generated reports, and the Excel sheet names are currently in Traditional Chinese. Column names (for example `mainprocess`, `subprocess`, `count`, `executions`, `median_s`, `status`, `delta_s`) are in English so that scripts can read them.

## Quick start

```bash
pip install -r requirements.txt
python process_log_analyzer.py analyze examples/sample_process.log -o out --formats html,pdf,xlsx
```

`examples/sample_process.log` is a fully synthetic log (a made-up recipe with 40 dies) that ships with the repository, so you can try every feature without real data. Run `python process_log_analyzer.py` without arguments to open the GUI.

## Contents

- [Quick start](#quick-start)
- [Screenshots](#screenshots)
- [Key features](#key-features)
- [Input format](#input-format)
- [Installation](#installation)
- [Usage](#usage)
- [Custom rules](#custom-rules)
- [How the analysis works](#how-the-analysis-works)
- [Outputs](#outputs)
- [Performance and large files](#performance-and-large-files)
- [Limitations](#limitations)
- [Project structure](#project-structure)
- [Privacy](#privacy)
- [Changelog](#changelog)
- [License](#license)
- [AI assistance](#ai-assistance)

## Screenshots

All screenshots were made from the synthetic sample log.

| Main window (light theme) | Built-in help page (dark theme) |
| --- | --- |
| ![Main window, light theme](docs/screenshots/gui_light.png) | ![Built-in help page, dark theme](docs/screenshots/gui_dark_help.png) |

| Per-die cycle-time breakdown | A vs B step comparison |
| --- | --- |
| ![Per-die cycle-time breakdown chart](docs/screenshots/report_die_breakdown.png) | ![A vs B step comparison chart](docs/screenshots/compare_steps.png) |

| Die cycle trend over several logs | Die cycle by wafer position |
| --- | --- |
| ![Die cycle trend chart](docs/screenshots/trend_cycle.png) | ![Wafer map of die cycle time](docs/screenshots/report_die_map.png) |

## Key features

- **GUI and CLI in one file.** Run it without arguments for the tkinter GUI, or use the `analyze`, `compare` and `trend` subcommands in scripts.
- **Single analysis.** Step durations, polling blocks, subprocess waits, prober/tester handshake waits, per-die cycle time and its composition, slow-step outliers, alerts, and a `FAILED` classification.
- **Zero configuration.** The die process and the handshake listener are detected automatically from the log itself, and both can be overridden.
- **A/B comparison.** Compare two logs, or two time windows of the same log (for example before and after a maintenance action). Each side has its own time range and label.
- **Trend over many logs.** Order any number of logs by time, flag the ones whose die cycle differs from the rest together with the step responsible, and warn about slow drift. Previously saved `report_summary.json` files can be used instead of the raw logs.
- **Wafer map.** Die cycle time by XY position, to see whether slow dies cluster.
- **Custom rules.** A JSON file adds categories, alerts, known-normal `FAILED` lines and thresholds for recipes with other naming, without editing the code.
- **Six output formats.** `html`, `pdf`, `xlsx`, `md`, `json`, `png`, freely combined. The default is `html,xlsx`.
- **Light and dark themes.** The GUI follows the OS setting on Windows, macOS, and Linux, or can be fixed to light or dark. The HTML report follows the browser/OS setting and has a manual toggle plus a print layout.
- **Font zoom and responsive layout.** `Ctrl` + `+` / `-` / mouse wheel to zoom, `Ctrl+0` to reset. High-DPI aware. Checkboxes and buttons wrap when the window gets narrow, and the divider between the settings and message areas can be dragged.
- **Built-in help.** A help tab in the GUI holds the full user guide and the analysis rationale, with a clickable table of contents.
- **Large-file safeguards.** Streaming reads, direct `.gz` support, polling-line collapsing, time/process/line filters, an event cap, and capped outputs. See [Performance and large files](#performance-and-large-files).
- **Cancellable runs and remembered settings.** The GUI shows progress, can cancel a run, and stores theme, font size, output folder, formats, and window size in `.process_log_analyzer.json` in the user's home folder.

## Input format

Each line is tab-separated:

```
timestamp<TAB>Background(process)<TAB>step id<TAB>"step name":<TAB>message[<TAB>extra fields]
```

A made-up example (`<TAB>` stands for a real tab character):

```
3/14/2030 09:15:02.417<TAB>Background(Main)<TAB>120<TAB>"Adv Delay: 1000ms":<TAB>Advanced Delay successfull. Wait for 1000 ms
```

- The timestamp is `M/D/YYYY HH:MM:SS.mmm` or `D/M/YYYY HH:MM:SS.mmm` (24-hour clock). The date order is detected automatically, see [Limitations](#limitations) for the ambiguous case.
- Lines with fewer than five fields, an unparsable timestamp, or a non-numeric step id are skipped and counted. The report summary states how many lines were skipped.
- Encoding is detected as UTF-8, with cp1252 as the fallback.
- Plain text (`.log`, `.txt`) and gzip (`.gz`) files are accepted.

**Before you start, confirm that your file really is a correctly formatted process log.** The tool cannot make sense of other log types.

## Installation

Requirements:

| Component | Needed for | Notes |
| --- | --- | --- |
| Python 3.8+ | everything | |
| pandas | everything | |
| matplotlib | charts and the PDF report | Without it, reports are still written, without charts |
| openpyxl | the Excel workbook | Without it, each sheet is written as a separate CSV file |
| tkinter | the GUI | Bundled with the standard Windows Python installer |
| psutil | optional | Lowers the event cap automatically when free memory is short |

```bash
pip install -r requirements.txt
pip install psutil        # optional
```

There is no package to install. Copy `process_log_analyzer.py` anywhere and run it.

## Usage

### GUI

```bash
python process_log_analyzer.py
```

1. Pick the **single analysis**, **compare two logs**, or **trend** tab. The trend tab takes a list of files or a folder instead of steps 2 and 3.
2. Browse to the log file (or to Log A and Log B, which may be the same file).
3. Optionally fill in a time range. Empty means the whole file.
4. Check the output folder and the output formats in the settings area.
5. Start the analysis. When it finishes, the message area lists the summary and the output paths, and buttons open the report or the output folder.

### CLI

```bash
# Single analysis
python process_log_analyzer.py analyze tool.log -o out
python process_log_analyzer.py analyze tool.log -o out --since 12:15 --until 14:30
python process_log_analyzer.py analyze tool.log.gz -o out --formats html,pdf,xlsx,json

# Focus on some processes, with a different die process name
python process_log_analyzer.py analyze tool.log -o out \
    --include die,main --exclude monitor --die-process My_Die_Process

# Quick trial on a huge file
python process_log_analyzer.py analyze huge.log -o out --max-lines 500000 --max-events 500000

# Keep every polling line as its own event
python process_log_analyzer.py analyze tool.log -o out --no-collapse

# Compare two logs
python process_log_analyzer.py compare before.log after.log -o cmp \
    --label-a before --label-b after

# Compare two time windows of the same log
python process_log_analyzer.py compare tool.log tool.log -o cmp \
    --since-a 12:15 --until-a 13:00 --label-a early \
    --since-b 13:30 --until-b 14:30 --label-b late

# Trend over every log in a folder, flag differences of 5% or more
python process_log_analyzer.py trend logs/ -o trend --threshold 5

# Trend from previously saved JSON summaries, without the raw logs
python process_log_analyzer.py trend history/*/report_summary.json -o trend

# Apply custom rules
python process_log_analyzer.py analyze tool.log -o out --rules my_rules.json

# Legacy form, same as "analyze"
python process_log_analyzer.py tool.log
```

Other entry points: `gui`, `--gui` or no arguments open the GUI, `--version` prints the version, and `analyze -h` / `compare -h` / `trend -h` list every option with a description. `--formats` also accepts the aliases `excel`, `markdown`, `htm` and `images`. A mistyped file name in the legacy form is reported as "file not found".

| Option | Default | Meaning |
| --- | --- | --- |
| `-o`, `--out` | `log_analysis` | Output folder |
| `--formats` | `html,xlsx` | Comma-separated list of `html`, `pdf`, `xlsx`, `md`, `json`, `png`, or `all` |
| `--since`, `--until` | none | Time range for `analyze` |
| `--since-a`, `--until-a`, `--since-b`, `--until-b` | none | Time ranges for `compare` |
| `--label-a`, `--label-b` | none | Names for the two sides in the compare report |
| `--include` | none | Keep only processes whose name contains one of these substrings (comma-separated, case-insensitive) |
| `--exclude` | none | Drop processes whose name contains one of these substrings. Applied after `--include` |
| `--die-process` | `auto` | Process that measures each die. `auto` picks the process that sends the most `BIN` answers; otherwise give the exact, case-sensitive name |
| `--listener` | `auto` | Subprocess used to wait for the prober/tester. `auto` picks the subprocess most often started right after a `Send Answer` (at least 3 times) |
| `--rules` | none | JSON file with [custom rules](#custom-rules) |
| `--threshold` | `10` | Percent difference in median die cycle that gets a log flagged (`trend` only) |
| `--max-lines` | `0` (unlimited) | Read only the first N raw lines of the file |
| `--max-events` | `2000000` | Cap on the number of events kept after collapsing |
| `--no-collapse` | off | Do not collapse repeated polling lines |
| `--no-events-csv` | off | Do not write `events.csv` (`analyze` only) |
| `--no-charts` | off | Skip charts |
| `--top` | `30` | Number of rows in the "most time-consuming steps" table |

Time values accept:

| Form | Example | Meaning |
| --- | --- | --- |
| Time of day | `11:30`, `11:30:15` | On the date of the first line of the log |
| Date and time | `2030-03-14 11:30`, `2030/03/14 11:30`, `3/14/2030 11:30` | Absolute |
| Date only | `2030-03-15` | Start means 00:00, end means 23:59:59.999 of that day |

Both ends are inclusive. If both values are times of day and the end is earlier than the start (`23:00` to `01:00`), the end is taken as the next day.

In `compare`, every setting except the time range and the label applies to both sides.

## Custom rules

The built-in categories and alerts match English keywords. If your recipe uses other names, pass a JSON file with `--rules` (or the rules field in the GUI). Every section is optional:

```json
{
  "categories": [
    {"name": "Contact (Z axis)", "step": "^\\(Z_TABLE"}
  ],
  "alerts": [
    {"name": "Needle cleaning", "pattern": "Starting Process: Clean Needles"}
  ],
  "normal_failed": ["Message Open Time"],
  "thresholds": {"slow_die_ratio": 1.2, "outlier_factor": 5, "outlier_min_s": 10}
}
```

| Key | Effect |
| --- | --- |
| `categories` | Categories for the die composition. `step` matches the step name, `msg` the message; if both are given, both must match. Checked before the built-in rules, first match wins |
| `alerts` | Extra alerts. `pattern` matches the message |
| `normal_failed` | `FAILED` lines whose step name or message contains one of these are treated as normal instead of "to check" |
| `thresholds` | Slow-die ratio (default 1.3), slow-step factor (default 5) and minimum seconds (default 10) |

`step`, `msg` and `pattern` are case-insensitive regular expressions. Keys starting with `_` are comments. Errors stop the run and name the faulty entry. [`examples/rules_example.json`](examples/rules_example.json) is a starting point.

## How the analysis works

### 1. A line is written when its step completes

This is the observation everything else rests on. Because the log line appears at completion time:

```
step duration = timestamp of this line - timestamp of the previous line of the SAME process
```

The rule is validated with steps of known length. Delay steps such as `Adv Delay: 1000ms` must come out at about 1.00 s, and they do. If the timestamp marked the start of a step instead, those numbers would not line up.

Two details: a `Start` line gets no duration (the process was idle before it), and neither does the first line of each process run.

### 2. Durations are computed per process

Several `Background(...)` processes run concurrently and their lines interleave. Subtracting adjacent lines of the raw file would mix unrelated processes, so events are grouped by process first and differenced inside each process's own timeline.

### 3. Polling lines are collapsed

While waiting, a process may log the same step every few milliseconds. During parsing, a line is merged into the previous event of the **same process** when step id, step name, and result class (`OK`, `FAILED`, `NO_RESULT`, `OTHER`) are all identical.

- The merged event keeps the repeat count, the first and last timestamps, and the last message.
- `Start` and `End` are never merged.
- A different step in the same process, or a change of result, ends the block. Lines of other processes do not.
- The duration of a merged event is the length of the whole wait.

This gives two counters with different meanings:

| Column | Counts | Reading |
| --- | --- | --- |
| `count` | events | One polling wait is one event |
| `executions` | raw lines | One polling wait counts once per repeat |

`total_s` is nearly the same with or without collapsing. `mean_s`, `median_s`, and `max_s` are per event, so with collapsing they describe "how long one wait lasted" instead of "how long one poll took". A step whose `count` is far below its `executions` is a polling step.

### 4. Sessions and runs

- **Session.** If the whole tool (all processes together) writes nothing for more than 30 minutes, the log is split into sessions, on the assumption that the software was restarted or logging was interrupted. The silence is measured on all lines **before filtering**, so `--include` or `--exclude` cannot create false splits. Durations never span a session boundary, otherwise the first step after a restart would appear to take hours.
- **Run.** Each `Start` line of a process, and each session change, begins a new run of that process. The runs table marks runs that were already active when the log began or still active when it ended.

### 5. mainprocess and subprocess waits

- A **mainprocess** starts another process with `Run X` and waits for it with `Check Process State: X`.
- The **subprocess** is the process X that was started.
- The relationship is relative: one process can be the subprocess of one process and the mainprocess of another.

The wait is measured from the `Run X` line to the first successful `Check Process State: X` line of the same mainprocess. The exec result reported at the end is recorded too.

**Double-counting caveat.** The time a mainprocess spends waiting already contains the subprocess's own time. Adding the mainprocess wait to the subprocess's step durations counts the same seconds twice. Step statistics are kept per process, and `Check Process State` steps should be removed before summing across processes. Compare reports flag these steps in a type column and leave them out of the summary and the top-changes chart.

### 6. Prober/tester handshake attribution

The tool and the prober/tester exchange commands over Ethernet. After a process sends an answer (`Ethernet Server Send Answer`), it starts a listener subprocess and waits for the next command. The listener is detected automatically as the subprocess most often started right after an answer (at least three times), or set with `--listener`. Each such wait is attributed to the most recent answer sent earlier by the same mainprocess. The result reads as: "after we sent this answer, how long did the other side take to send its next command?" Answers are grouped by command keyword with numeric arguments stripped, so coordinates do not fragment the groups. Long waits here usually mean the tester is measuring, not that the tool is slow.

### 7. Die cycles

- **Segmentation.** Inside the die process (detected automatically as the process that sends the most `BIN` answers, or set with `--die-process`), an answer that starts with `BIN` ends a die. The next die starts at that same instant, so a cycle is the time between two `BIN` answers and the category seconds add up to the cycle exactly. Each new run of the die process restarts the segmentation. A die cut off by the time window or the end of the log is not counted.
- **Steady state.** The first die of each run spans from `Start` to the first `BIN` and includes initialisation, warm-up delays, and the first alignment. It is excluded from medians, means, and the composition. If fewer than two dies would remain, nothing is excluded. If the recipe restarts the die process for every die, the summary warns that every die is a "first die".
- **Category breakdown.** Each step inside a die is assigned to the first matching category, by keywords in the step name:

| Order | Category | Matched by |
| --- | --- | --- |
| 1 | Prober/tester reply wait | `Check Process State` on the handshake listener |
| 1 | Waiting for a subprocess | any other `Check Process State` |
| 2 | Optical alignment scan | `Profile Scan`, `Area Scan`, `Spiral`, `Gradient` |
| 3 | Fixed delay | `Delay` |
| 4 | Axis motion | `Move`, names starting with `[` (axis names), or `move` in the message |
| 5 | DAQ / optical power reading | names starting with `DAQ`, or containing `OPM` |
| 5 | Data saving | `Save Data`, `Create New Part` |
| 5 | SECS/GEM | `SECS GEM` |
| 6 | Vision | `Vision`, `Acquire`, `Shape`, `Autofocus` |
| 6 | Other (logic, strings, timers) | everything else |

- **Slow dies.** Dies whose cycle exceeds 1.3 times the steady-state median are flagged. The summary lists the five slowest, each with the steps over 60 s that explain it (handshake waits excluded).
- **Per-die step contribution.** "How many seconds does this step add to one die, on average", summed over repeats within a die. It uses **complete, steady-state dies only**: a first die would inflate the average, a partial die would deflate it. The result does not depend on window length or die count, which is what makes two logs directly subtractable.

- **Wafer map.** The `XY a b` answers of the die process give the position. Each cell shows the steady-state cycle at that position (median if measured more than once). The axes list only coordinates that occur in the log, and Y increases downwards, so the orientation may differ from the prober display.

### 8. Slow-step outliers

Goal: find a step that is normally fast and was slow once. Each execution is compared with the median of the **other** executions of the same step in the same process (leave-one-out), so with only two or three samples the outlier cannot contaminate its own baseline. An execution is reported when both hold:

- it took at least 10 s, and
- it took at least 5 times the leave-one-out median (the baseline is floored at 0.5 s).

A step needs at least two executions. Polling blocks with three or more repeats and all `Check Process State` steps are excluded, because their length is decided by someone else. Each hit carries the original line number.

### 9. FAILED classification and alerts

In these logs `FAILED` mostly means "condition not met": a poll that asked "done yet?" and got "no", or a comparison that evaluated to false and sent the recipe down another branch. A `FAILED` line is classified as **polling/condition (usually normal)** when its step name or message matches a known list (for example `Check Timer`, `Compare`, `Logical Operation`, `Numeric Comparison`, `Running Not Finished`, `No unprocessed Commands`, timer and counter setup). Everything else is **to check**, meaning "not on the known-normal list", not "definitely an error".

A message containing `successful` counts as `OK`. A save step that successfully stores the value `FAILED` is `OK` as a step, and is raised as an alert instead.

Alert rules look at message content and are independent of the `FAILED` classification:

- a subprocess ended with an exec result other than OK
- a saved `Status` or `BIN` value starts with `FAIL`
- an external application was run (`Run External Application`)
- a message box was shown (`Configure Message`)
- a SECS/GEM step failed
- deleting old files failed

External applications and message boxes are not necessarily errors. They are listed because they often explain extra time. Alerts and `FAILED` lines are both counted in raw lines.

### 10. Compare report

All column names in the compare output are English; cell values such as the basis or status labels are Chinese.

The step comparison has one row per (process, step). The `basis` column gives the unit of `A_s`, `B_s`, and `delta_s`:

| Basis | Applies to | Value |
| --- | --- | --- |
| per die | steps of the die process, when both sides have usable dies | per-die step contribution from complete, steady-state dies |
| per active hour | all other steps | total step time divided by the log's active hours (sum of session lengths, so tool downtime between sessions is excluded) |

The two bases have different units, so `delta_s` should not be ranked across them. Rows are sorted within each basis, and the top-changes chart shows per-die rows only (per-hour rows only when neither side has usable dies).

| Column | Values |
| --- | --- |
| `status` | in both; only in A / only in B (the process ran on both sides but the step appears on one, typically a recipe change or a different branch); only in A / only in B because the whole process did not run on the other side (typically the time windows cover different phases) |
| `type` | marks `Check Process State` waits as "already includes subprocess time, do not add up" |

Per-execution medians are compared as well (`delta_median_s`, `median_ratio`). A large `delta_s` with an unchanged median means the step ran more often, not that each execution got slower. Metric rows (`metric`: die count, steady-state cycle median, category seconds, alert counts, and so on) are listed side by side with `diff` and `change_pct`. The die composition sheet uses `category`, `A_median_s`, `B_median_s`, `diff_s`.

### 11. Trend report

Each log is analysed on its own, then the logs are ordered by start time.

- **Flags.** The median die cycle of a log is compared with the median of the **other** logs (leave-one-out). A difference of at least `--threshold` percent is flagged, with the step whose per-die seconds changed the most. At least three logs with die cycles are needed; with two there is no telling which one is off.
- **Drift.** With five or more logs, the median of all pairwise slopes (Theil-Sen) shows whether the cycle keeps moving in one direction. A warning needs at least 80% of the pairs to agree and a total change of half the threshold, so one slow log does not trigger it.
- **Unreadable files** are skipped and named in the summary.

## Outputs

Only the selected formats are written.

| Format | Single analysis | Comparison | Content |
| --- | --- | --- | --- |
| `html` | `report.html` | `compare_report.html` | Main report: summary, charts, key tables, table of contents, theme toggle, print layout |
| `pdf` | `report.pdf` | `compare_report.pdf` | Summary, one chart per page, key tables (up to 25 rows and 9 columns each) |
| `xlsx` | `analysis.xlsx` | `compare.xlsx` | Full tables, one sheet per topic |
| `md` | `report.md` | `compare_report.md` | Text summary and tables. Charts are embedded only when `png` is also selected |
| `json` | `report_summary.json` | `compare_report_summary.json` | Metrics summary, suited to long-term trend tracking |
| `png` | `report_charts/` | `compare_report_charts/` | One numbered image per chart |
| (CSV) | `events.csv` | not written | Per-event detail with computed durations. On by default, disable with `--no-events-csv` |

Main sheets of `analysis.xlsx` (sheet names are in Traditional Chinese; empty tables are omitted):

- Run information (`item`, `value`): settings, file, line counts, whether data was truncated, and the die process and listener actually used.
- Process summary and process runs.
- Step statistics per (process, step): `count`, `executions`, total, mean, median, p95, max.
- The 50 slowest single events, and polling blocks (three or more repeats) with wait length and poll interval.
- subprocess waits: statistics and per-call detail.
- Handshake statistics, handshake detail, and received commands.
- Die cycles: coordinates, start/end, cycle, BIN, seconds per category.
- Steps over 2 s inside dies, and the per-die step contribution.
- Profile scan results of the die process: peak value, final value, duration.
- Slow-step outliers, alerts, and the `FAILED` classification.
- Values the tool itself stored with `Save Data`, including its own timing KPIs for cross-checking.
- Global gaps: stretches of 30 s or more with no line at all.

`compare.xlsx` holds the metric, step, process, subprocess-wait, handshake, die-composition, and alert comparisons, plus the slow-step outliers of both sides.

`trend` writes the same formats under the name `trend_report` (for example `trend_report.html`), and `trend.xlsx` with an overview, die composition, die steps, and all metrics per log.

If an old report cannot be overwritten because another program has it open (common with Excel on Windows), the new one is saved under a name with a timestamp.

## Performance and large files

- **Streaming.** The file is read line by line and never loaded whole. `.gz` files are read directly.
- **Collapsing at parse time.** Repeated polling lines are merged while reading, so the logs with the most polling noise shrink the most.
- **Early stop.** Once a line is more than 10 minutes past `--until`, reading stops.
- **Event cap.** `--max-events` defaults to 2,000,000 (roughly 1 KB of peak memory per event). With psutil installed, the cap is lowered automatically to fit half of the available memory, with a floor of 100,000. When the cap is reached, reading stops and the report is marked as truncated, with the line number.
- **Capped outputs.** Each Excel sheet holds at most 200,000 rows. `events.csv` is skipped above 1,000,000 events. The timeline chart is simplified above 20,000 process runs.
- **Line guards.** Lines longer than 4,000 characters are truncated, and only the first 300 characters of a message are kept.
- **Warnings instead of crashes.** Files over 200 MB trigger a notice, and a `MemoryError` is reported with suggestions.

Reference benchmark on a synthetic test file: about 1,000,000 lines (about 130 MB) analysed in roughly 25 to 32 seconds, with about 600 MB peak memory, on a 2-core machine.

If memory runs out, try in this order: set a time range, filter processes, drop `events.csv`, lower `--max-events` or set `--max-lines`, and keep collapsing on.

## Limitations

- **Keyword and recipe-naming dependence.** The category breakdown, handshake pairing, subprocess detection, alerts, and `FAILED` classification all match English keywords in step names and messages, written for one family of recipes. With other naming, items fall into "other" or "to check". The durations stay correct; only the grouping degrades. [Custom rules](#custom-rules) can extend categories, alerts, and the normal-`FAILED` list, but not the handshake and subprocess keywords.
- **Die detection needs `BIN` answers.** No `BIN` answer, or a wrong manual `--die-process`, means no die cycles. Auto-detection picks the process with the most `BIN` answers, which is checked in the summary. If the die process is restarted for every die, steady-state exclusion and the per-die basis stop being meaningful.
- **Step names are labels.** Statistics group by step name. A step named after one delay value but configured with another is grouped under its name.
- **Millisecond resolution.** Steps that take a few milliseconds have a large relative error. Trust their totals, not single values.
- **Durations include scheduling gaps.** A duration is "previous line to this line" and contains any pause between two steps.
- **Idle time is not removed from the per-hour basis.** Active hours exclude downtime between sessions, but not time when the tool is running and idle. If the two logs differ a lot in idle share, align them with time ranges first.
- **Ambiguous date order.** The first 5,000 lines are checked for a date part above 12. If that is inconclusive, the part that changes at a day rollover decides. A single-day log that remains ambiguous is read as M/D/Y, and the summary says so.
- **Time-of-day ranges on multi-day logs** refer to the date of the first line. Use a full date for later days.
- **`--max-lines` counts from the top of the file**, not from the start of the time range.
- **Handshake pairing has no time limit.** A listener started without a preceding answer is attributed to an earlier one.
- **Filtering out a mainprocess** can empty the subprocess, handshake, and die tables, since they are paired through mainprocess lines.
- **Shared compare settings.** Only the time range and label differ between A and B.
- **Non-UTF-8 text** is decoded as cp1252. Some characters in messages may be garbled, which does not affect the numbers.
- **Language.** GUI and report text are Traditional Chinese only for now.

## Tests

```bash
python -m unittest discover -s tests -v
```

34 tests run against logs generated by `examples/make_sample_log.py`. They check, among other things, that a 1000 ms delay step measures 1.00 s, that polling lines collapse, that the die process and listener are auto-detected, that a stalled axis move is flagged, that D/M/Y dates and `.gz` input work, that a log split by a one-day gap becomes two sessions, that a log stretched by 10% compares as exactly +10%, that a slow log and a slow drift are found in a trend, that faulty rules files are rejected, and that every output format is written. Only the standard library `unittest` is needed.

## Project structure

```
.
├── process_log_analyzer.py   # the whole tool: parser, analysis, compare, trend, reports, GUI, CLI
├── examples/
│   ├── make_sample_log.py    # generator for the synthetic sample log
│   ├── rules_example.json    # example custom rules for the sample log
│   └── sample_process.log    # synthetic sample (made-up recipe, 40 dies)
├── tests/
│   └── test_analyzer.py      # unittest suite, synthetic data only
├── CHANGELOG.md              # version history (Traditional Chinese)
├── LICENSE                   # MIT License
├── README.md                 # this file
├── README.zh-TW.md           # Traditional Chinese README
├── requirements.txt          # pandas, matplotlib, openpyxl (psutil optional)
├── .gitignore                # keeps logs, generated reports and GUI settings out of Git
└── docs/
    └── screenshots/          # images used by the READMEs
```

Inside `process_log_analyzer.py` the code is organised in numbered sections: streaming parser, analysis, pipeline, comparison, charts and report writers, GUI, and CLI.

## Privacy

Process logs from production equipment can contain wafer, lot, and carrier identifiers, recipe names, machine names, and file paths. **Never commit real production logs or reports generated from them to this repository.** Use synthetic or fully anonymised data for examples, screenshots, and issues. The screenshots and the sample log in this repository are fully synthetic. The included `.gitignore` excludes `*.log`, `*.gz` and generated reports by default. Generated reports include the input file path, so review them before sharing.

## Changelog

See [CHANGELOG.md](CHANGELOG.md) (Traditional Chinese).

## License

Released under the [MIT License](LICENSE).

## AI assistance

This project was developed with AI assistance.
