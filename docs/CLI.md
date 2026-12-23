# DataSure Command Line: Design and Rules

How the `datasure` commands are named, what every command must do, and what is
planned. Read this before adding or changing a command. To use the commands,
run `datasure help`.

## Principles

- **Same work as the app.** A command calls the same Python functions as the
  app, so both give the same result. Commands never have their own version of
  the logic.
- **Always visible in the app.** `datasure open` shows what the commands did.
  People review checks in the app, not in the terminal.
- **Stop rather than guess.** If a command could mean two things, it changes
  nothing and says what to type.
- **Works for people and agents.** Every command has help with a real example,
  and `--json` output.

We follow the [Command Line Interface Guidelines](https://clig.dev/), except
where [listed below](#where-we-differ-from-cligdev).

## Names

Commands read as **thing, then action**: `datasure project create`. These rules
exist so that no two commands can be mistaken for each other:

1. **A command exists once.** Before adding one, check the
   [command list](#command-list), including the planned ones, and add yours
   there in the same pull request. There are no aliases or second spellings.
2. **One verb, one meaning, everywhere.** Verbs come from `VERBS` in
   `cli_commands.py`. Add a verb only if none there fits, and state its meaning.
3. **`delete` is only for whole projects.** Anything smaller uses `remove`,
   so a mistyped group can't turn a small change into a lost project.
4. **Group names are singular:** `project`, `dataset`, `report`. `projects list`
   is an error, not a second way to type it.
5. **Names can't be shortened.** `project del` and `--y` are errors. A typo gets
   a suggestion ("Did you mean 'delete'?"), which is never run for you.
6. **An option means the same in every command.** `-p` is always the project,
   `-o` the output file, `-f`/`--force` replaces a file, and `--yes` goes ahead
   with a command that would otherwise only say what it would do.
7. **At most one value without a name.** Two could be typed in the wrong order,
   so the others are options: `prep add rename --from age --to edad`, not
   `prep add rename age edad`.
8. **A command that adds says so.** Dropping columns in prep *adds* a step, so
   it is `prep add drop-columns`, and only `prep remove` takes a step away.

`TestNoTwoCommandsCanBeConfused` in `tests/test_cli_commands.py` checks that
commands and verbs are unique and listed here, that `delete` is only for
projects, and that nothing can be shortened. Reviewers check the rest: whether
two names look alike, whether a group is singular, and whether an option or a
declared effect means what it says.

## Commands that change or delete

Each command declares an `effect`, shown by `datasure commands`:

| Effect | Meaning | Rule |
| --- | --- | --- |
| `reads` | Changes nothing in the project. It may write a file you asked for | None |
| `changes` | Adds or edits | Says which project it changed |
| `replaces` | Can overwrite what is there | You name the project with `-p`, see the result of a test, and add `--yes` |
| `deletes` | Removes something | You name the target and its project in the command, and add `--yes` |

- **A command that deletes or replaces never uses the current project or
  `DATASURE_PROJECT`.** Inside a project it needs `-p`: `dataset remove survey -p
  "Endline" --yes`. `_selected_project` enforces this.
- **It also needs the exact name, including capitals.** Other commands ignore
  case. Otherwise, repeating a delete could remove a project with a similar name.
- Two projects can't be created with names that differ only in capitals or
  outer spaces.
- Without `--yes`, a deletion says what would go and changes nothing.
- `project delete` moves the project to `cache/.trash`, and `project restore`
  brings it back. Deleting in the app is permanent.
- Nothing is overwritten silently. Creating something that exists is an error,
  and replacing a file needs `--force`.
- Commands that add a dataset or a prep step also take `-n`/`--dry-run`.
  `project apply` doesn't need it, because without `--yes` it only tests.

## Choosing the project

In this order: `-p "NAME"`, the `DATASURE_PROJECT` variable, then the project
remembered by `project use`. With none set, the command stops and lists the
projects. A name matching several projects also stops, and so does an empty
`-p ""` or an empty variable, which usually means a script went wrong.

`project use` is shared by every terminal on the computer. If one terminal
changes it, the next command in another terminal follows. So:

- **Scripts and agents always use `-p` or `DATASURE_PROJECT`.**
- People working on two projects at once do the same.

**The folder matters too.** In a folder with a `pyproject.toml`, DataSure keeps
its projects in that folder's `cache`; anywhere else, it uses one place for the
whole computer. Commands say so when they use a folder's own projects, and
`--json` results include each project's `folder`. #526 proposes
`DATASURE_CACHE_DIR` to set it directly.

## Help, output and errors

- Help gives the purpose, every option and its allowed values, and at least one
  example that runs. `datasure help project create` and
  `datasure project create --help` say the same.
- `COMMANDS` in `cli_commands.py` is the only list. Parsing, help and
  `datasure commands --json` all come from it, so they can't disagree.
- Results go to standard output, errors to standard error. With `--json`, both
  are JSON, and an empty list is `[]`. A mistyped command is always plain text.
- Exit codes: `0` done, `1` failed, `2` mistyped or incomplete, `130` stopped
  with Ctrl+C.
- Every error says what happened and what to do next.
- A bug says it is a bug, saves its details in `cache/cli-error.log` and links
  to the issue page.
- An option that would have no effect is an error, as are two that disagree.
- A damaged project list stops every command. It never looks like "no projects".
- Anything that takes more than a moment says it has started.
- Passwords are typed at a hidden prompt, or read with `--password-stdin` in
  scripts. Never an option or an environment variable, because other programs and the
  terminal's history can show them.
- A prompt appears only when a person is at the terminal. In a script, the
  command fails and names the option to use, and never waits.

## Sharing a setup

A setup file is a recipe: which datasets to read, how to prep them, how to check
them and, if you ask, how to correct them.

```bash
datasure project export -p "Baseline" -o baseline.json     # you
datasure project apply baseline.json -p "Endline"          # they test it
datasure project apply baseline.json -p "Endline" --yes    # they use it
```

**What the file holds.** Never the survey data, passwords or keys. `export` leaves
out corrections and backcheck decisions unless you add `--with-corrections`,
because they hold survey answers. The app's export includes them by default. The
file does hold SurveyCTO usernames, server and form names, and any value typed
into a prep step, so read it before sharing it.

**What `apply` does:**

1. It copies the project, data included, to a temporary folder.
2. It runs the whole file on the copy, in this order: data, prep steps,
   reports, corrections. It stops at the first part that has a problem and lists
   every problem in that part.
3. Without `--yes`, or after any problem, it discards the copy.
4. With `--yes`, the copy takes the project's place, and the old project goes to
   the trash. Going back is exact, data included.

So the test is the real run, and a project is never left half set up.

- **It adds and replaces, and never removes.** Each line says `ADD`, `REPLACE`,
  `SAME`, or `KEEP` for what only the project has.
- **A dataset the project already has keeps its own form and data.** That is how
  one round's checks are used on the next round's form.
- **`--yes` can't skip a problem.**
- A new dataset from a file needs `--data ALIAS=PATH`, and an encrypted form needs
  `--key-file ALIAS=PATH`. For SurveyCTO, connect the project first with
  `connection add`.
- A replaced report keeps each person's view settings, and its backcheck decisions
  unless the file has its own.

**Writing a file by hand** (or having an agent do it) works too. The easiest start
is an export from a similar project. The test names any part that is missing or
that DataSure can't read.

**What the rules flag.** For each report in the file, the test counts the answers each
check flags in each column, before and with the file, so a rule can be judged before it
is saved. An answer that breaks two rules counts once here, and twice in the number of
the Outliers check. Missing counts columns with no answers, and GPS counts interviews.

**A rule DataSure can't read is refused.** That includes a misspelled setting or kind of
rule, which would otherwise be left out without a word.

**Every check must work.** The test ends by running the checks of each report in the
file, and of other reports whose data the file changes. It refuses a column chosen
inside a check that isn't in the data, and an outlier column that isn't numeric.
Most of these don't look like errors in the app: Backchecks, for example, skips a
column it can't find. A report that was already broken doesn't block the file.

**Limits.** A rule that works but makes no sense, such as a wrong limit, isn't
noticed. GPS columns without coordinates only show as "no result yet" in
`report show`. Applying needs free space for a second copy of the project, and the old copy stays in
`cache/.trash` until you delete it.

## Looking at a dataset

`dataset show` gives what is needed to choose a report's columns and checks: each
column's question, type, choices, skip logic and limits, and a summary of its answers.

- The questions come from the SurveyCTO form or the dataset's data dictionary. Without
  one, they are null.
- The numbers are those of Descriptive Stats, on the data the checks read, with the
  project's missing codes left out.
- `asked` and `blank_when_asked` count only the interviews where the skip logic asks the
  question. They are counted on the data as loaded, before prep and corrections, and are
  null when the rule can't be worked out.
- **It prints totals, never single answers.** A column that may identify someone
  (`may_identify`) has no numbers. The form marks these columns; columns that look like a
  location, or that a report's GPS settings use, are always marked. Without a form, nothing else is, and the smallest and
  largest values are still real answers.

The [`choose-checks`](../.claude/skills/choose-checks/SKILL.md) skill guides an agent
from here to a tested set of rules.

## Reports

A **report** is the full set of checks on one survey: one page under **DQA
Reports** in the app, one row on Configure Checks. `report add` registers what
identifies the interviews and, if there is one, the backcheck:

```bash
datasure report add "Baseline HFC" --survey survey --key KEY --id hhid \
  --date submissiondate --enumerator enum_id --backcheck backcheck --backchecker bcer_id
```

- **It is checked before it is saved.** Every column must exist and hold the kind of
  value the app's form would offer, and the key can't have blanks or repeats. All
  problems are listed at once.
- **`report edit` changes only what you give**, and `--clear team` empties a field. It
  prints the old values, so a change can be put back.
- **`report show` runs every check** and gives its state, its number and what the
  number counts, from the functions behind the app's Summary. It changes nothing.
  `datasure help checks` says what each check does and needs.
- **`report show --check outliers` lists what one check flags**, one row per interview
  and answer, leaving out flags already accepted in the app. This prints survey
  answers; without `--check` only totals are shown. It never prints a home's location.
- **A flag is a question for the field team, not an error**, and the text says so.
- **A check can have its own setting.** Choosing another enumerator in the Outliers
  settings, for example, wins over the report's, also after `report edit`. `report show`
  lists these, and `report edit` warns about them.
- **`report remove` keeps the settings of its checks**, as the app does. A new report
  with the same name uses them again.
- A report can't be renamed here. The app can, but the settings of its checks stay
  behind under the old name.
- `REPORT_FIELDS` in `report_fields.py` is the only list of fields. The options, checks
  and `--json` names come from it.

In `--json`, each check has these values:

| Name | Holds |
| --- | --- |
| `check` | The check's name, the same as in the app's address (`?check=outliers`) |
| `state` | `flagged`, `no_issues`, `ready` (no result until the check's settings are chosen), `not_set_up`, `not_applicable` or `error` |
| `value` | The number as the app shows it, or null |
| `detail` | What the number counts, or why there is none |
| `outstanding` | What is left to look at: a count, or for `missing` the percent of columns that are empty |
| `resolved` | How many were corrected, accepted or given a cause; null if the check doesn't count them |

`column_problems` lists the columns used inside the checks that aren't in the data or
have the wrong type, with `used_by`, `dataset`, `column` and `reason`.

A failed check has the state `error` and the others still show, so the exit code
stays `0`: read `state`. `--check` adds `records`, a list with `key`, `id`,
`enumerator`, `column`, `value` and `reason`, null where one means nothing.

## Output for people and for scripts

Every command has two outputs, and only one is a promise:

| | For people (default) | For scripts and agents (`--json`) |
| --- | --- | --- |
| Can change | Any time, to read better | Only by adding |
| Contains | What you need next | Everything, including IDs and full paths |

- **A `--json` name is permanent.** New ones can be added, but none is renamed,
  removed or given another meaning. The same goes for exit codes, commands and
  options. `TestJsonIsAContract` fails when a name changes.
- `--json` is always asked for. Output never changes format because it is piped.
- A command about one thing returns an object, and a `list` command returns a
  list of objects, even with one item or none.
- A value that is unknown is `null`; its name is still there.
- A warning that a script needs is also a value: `project use` returns
  `overridden_by`.
- Tables have one item per line and no headings between rows, so
  `datasure project list | grep Baseline` works.
- Scripts check the exit code, not the wording of an error.

Because names are permanent, agree on them before a command ships.

## Commands that overlap

Two commands can run at once, or a command can run while the app is open.

### Protected now

| Overlap | What happens |
| --- | --- |
| Two commands create the same project, or look-alike names | One succeeds; the other fails and changes nothing |
| Several commands add different projects | All are kept; the project list is updated under a lock |
| Two commands delete or restore the same project | One succeeds; the other fails |
| Deleting a project the app may have open | Refused while any app runs on these projects. An app starting during a delete waits for it |
| A delete or restore is interrupted | Running it again finishes it. `project restore` also undoes a delete |
| A project is deleted while `open` starts the app | `open` fails and says the project is gone |
| Two commands start the app | Both use the same one |
| The project changes while a file is being applied | Nothing is applied, and the command says to run it again |
| `project apply` is interrupted | The project is unchanged. If it stops during the final swap, `project restore` brings the old one back |
| Applying a file while the app runs | Testing works. With `--yes` it is refused until `datasure stop` |
| Two commands, or a command and the app, change the dataset list or the connections | Both changes are kept: each reads, changes and saves under a lock |
| A project is deleted or replaced while a form is added to it | The delete is refused until the form has loaded |
| `dataset add` fails or is stopped during the download | The dataset is taken off the list again. If the computer stops, it stays listed without data, and `Load data` in the app loads it |
| Two commands, or a command and the app, change the reports | Both changes are kept: each reads, changes and saves under a lock. `report edit` stops if the report changed while it was being checked |
| A report is added while the app has the project open, or another project's opening deletes shared `output_view_N.py` files | The app creates the missing files before it builds its menu. All the files have the same content |
| Several apps are running | `stop` asks which one |
| A file is read while being written (current project, app address) | The reader sees the old or the new file, never half of one |

### Not protected yet

These must be solved before the commands shown ship:

| Risk | Plan | Before |
| --- | --- | --- |
| **Lost change.** Prep steps read a whole log, change it and write it back. If the app and a command do this together, the later write erases the earlier one. | One lock per project, as the dataset list has. The shared function takes the lock, **reads from the database again**, changes and writes. A lock alone isn't enough: corrections are cached for 30 seconds, and the Remove prep step window saves the list it read when it opened. | Editing datasets and prep steps |
| **Busy data.** DuckDB lets one program write at a time, so the other gets an error. Today a command reports it and asks to retry. | Wait up to 5 seconds ([#455](https://github.com/PovertyAction/datasure/pull/455)). This doesn't fix lost changes. | Any command |
| **Wrong prep step removed.** Step 3 may no longer be the same step if another change came first. | `prep list` shows a code for each step. `prep remove` needs the code and stops if it no longer matches; the app's Remove window must check it too. | Editing datasets and prep steps |
| **Dataset half removed.** `remove_dataset` drops the table for a name that differs only in capitals, but keeps the dataset listed. A correct removal keeps its old prep steps and corrections, which a new dataset with that name would pick up. | Require the exact name, and clear or deliberately keep the old steps. | Editing datasets and prep steps |
| **A load cut short.** `stop` ends the app even while it is loading data. | `stop` refuses during a load. | `dataset load` |
| **Failed download counted as loaded.** | A failed load exits `1` and keeps the old data ([#517](https://github.com/PovertyAction/datasure/issues/517), and the same for local files). | `dataset load` |

An app that wasn't started with this version's `datasure` command, such as an
older or hosted copy, isn't detected. Close it before deleting a project.

### Rules for new commands

1. Don't check and then act as two steps. Make the action itself fail if it lost
   the race: `mkdir()`, open with `"x"`, or work under `file_lock`.
2. Under a lock, read again before changing. Never save something read earlier,
   from a cache or from a page.
3. Replace files in one step with `os.replace`, or read and write them under the
   same `file_lock`.
4. Never write an empty result over existing data.
5. Refuse to change a read-only project (`read_only_reason`).
6. Test the overlap, as `TestOverlap` does.

## Command list

**Planned names are proposals** until agreed on
[#526](https://github.com/PovertyAction/datasure/issues/526).

| Command | Status | Does |
| --- | --- | --- |
| `project list` | Built | List projects, or the trash |
| `project create` | Built | Create an empty project |
| `project use` | Built | Choose the current project |
| `project show` | Built | Show one project |
| `project export` | Built | Save the setup to a file |
| `project apply` | Built | Set up a project from an exported file |
| `project delete` | Built | Move a project to the trash |
| `project restore` | Built | Bring it back |
| `open` | Built | See a project in the app |
| `stop` | Built | Stop the app |
| `commands` | Built | List every command |
| `help` | Built | Explain a command |
| `connection add` | Built | Connect a project to a SurveyCTO server |
| `connection list` | Built | List a project's servers |
| `connection list-forms` | Built | List a server's forms, and show that the password works |
| `connection remove` | Built | Disconnect a server |
| `dataset add scto` | Built | Add a SurveyCTO form and load its data |
| `report add` | Built | Add a report on a survey, and its backcheck |
| `report list` | Built | List a project's reports |
| `report show` | Built | Show the columns a report uses, and every check's result |
| `report edit` | Built | Change them |
| `report remove` | Built | Take a report off a project |
| `dataset show` | Built | Show a dataset's questions, and a summary of each |
| `dataset load` | Idea | Load data again |
| `dataset add file` | Idea | Add a dataset from a file |
| `dataset list`, `edit`, `remove` | Idea | Manage datasets |
| `dataset set-dictionary` | Idea | Choose a dataset's data dictionary |
| `prep list` | Idea | List a dataset's prep steps |
| `prep add column`, `transform`, `rename`, `drop-columns`, `drop-rows` | Idea | Add a prep step |
| `prep remove` | Idea | Take a prep step away |

This design is tested in three draft pull requests, and no more are planned:

1. **Projects, connections and forms** (#537): get data in, and share a setup.
2. **Reports** (#538): set up the checks, read their results, and have `project apply`
   refuse a file that breaks one.
3. **Choosing the checks:** `dataset show`, and a skill that helps a person or an agent
   choose them.

"Idea" marks a command the design has room for, but nobody is building. Until then,
`project apply` can add a dataset, a prep step or a check's rules from a file.

### To agree on #526

| Here | #526 proposes |
| --- | --- |
| `project` | `projects` |
| `connection add` | `auth scto` |
| `dataset load` | `data load` |
| `project export`, `project apply` | `config export`, `config apply` |

Only one of each pair should ever ship.

## Where we differ from clig.dev

Checked against the guidelines on 2026-12-22.

| Guideline | What we do | Why |
| --- | --- | --- |
| `-p` means port | `-p` means project; the port is only `--port` | People type the project far more often |
| No arguments shows help | `datasure` alone starts the app | It always has; changing it would break people's habits and scripts |
| Ask before a serious deletion | Never ask; require the name and `--yes` | The same for people, scripts and agents, and it can be undone |
| `--plain` and `--quiet` | Neither | Output is short, and `--json` is for scripts |

Not done yet:

- **Speed.** Commands take about a second to start, mostly loading Streamlit.
  The guideline is to show something within a tenth of a second.
- **`-` for standard input and output** in `project export` and `project apply`.
- **Links from each command's help** to its section in the user guide.

From the [Heroku CLI style guide](https://devcenter.heroku.com/articles/cli-style-guide)
we took the promise about `--json`, output that works with `grep`, and options
over unnamed values. We don't follow its plural groups (`apps`) or its rule
against `list` commands: `project list` says what it does, and typing `project`
alone shows help.

## Known behavior to state in help

- `prep add transform` with `replace` matches text inside a value, not the whole
  value, and only in the chosen column. Replacing `male` with `m` also turns
  `Female` into `Fem`.

## Adding a command

1. Agree on the name, and add it to the list above.
2. Put the work in a function without Streamlit that the app also uses.
3. Add it to `COMMANDS`, with its `effect`, description and an example.
4. Test the result, the errors, a repeated run and the overlap.
5. Change its status here to **Built**. The tests fail if you forget.
