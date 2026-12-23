---
name: choose-checks
description: Choose the data quality checks for a survey in DataSure and set them up with the datasure command line. Use when someone asks which checks to run on a survey or form, what limits to put on a question, which questions to backcheck, or to set up, review or adjust a DataSure report's outlier, constraint, GPS, duplicate or backcheck rules, including from pilot data.
---

# Choose the checks for a survey

Propose rules for a DataSure report, each with its reason, agree on them with the
person, and test them on the data before saving. The person decides.

## Principles

- **Data comes from people.** Honest answers vary, and memory is approximate. Leave
  room in every rule: a rule that flags good answers wastes the field team's time
  and teaches them to ignore flags.
- **A flag is a question for the field team, not an error.** Never correct, drop or
  fill in an answer because a check flagged it.
- **Never invent what only the study knows:** limits, missing codes (`-99` is not a
  given), targets, or which questions matter most. Propose, say why, and ask.
- **Data tests a rule; it isn't the reason for it.** Limits copied from data that
  already has errors treat those errors as normal.

## What each source is for

| Source | Tells you | Doesn't tell you |
| --- | --- | --- |
| The form | What can be answered: type, choices, skip logic, limits already enforced | What is plausible |
| Pilot data | What is typical, and which questions confused people | What this sample will look like |
| Data collected so far | What a rule would flag today | Whether those answers are wrong |
| The person | What is plausible here, and what matters to the study | |

A pilot differs from the main survey in place, sample and often in the form. Say so
when you use it, and give more room than the pilot suggests.

## Steps

### 1. See what there is

```bash
datasure project list
datasure project show -p "NAME" --json
datasure dataset show DATASET -p "NAME" --json
datasure help checks
```

Always give `-p`, so no other project is touched. Do the same for the pilot, if there
is one, and for the backcheck dataset. A long survey prints a lot: without `--json` you
get a short table, and `--column COLUMN` gives one column in full.

If the project already has a report, see its rules before proposing new ones, and ask who
chose them. `report show` gives its columns and results; only the export has the rules:

```bash
datasure report show "REPORT" -p "NAME"
datasure project export -p "NAME" -o setup.json
```

These print totals. **Don't use `report show --check` unless the person agrees:** it
prints survey answers. DataSure may hold data that your organization doesn't allow
in an AI tool; if you aren't sure, ask before reading anything.

In `dataset show`, look at:

- `label`, `type`, `choices`: what the question measures and in which unit.
- `constraint`: a limit the form already enforces. Don't repeat it.
- `asked_when`, `asked`, `blank_when_asked`: a blank is only a problem if the
  question was asked. `null` means nobody knows who was asked.
- `min`, `max`: values such as `-99` or `999` may be missing codes. Ask.
- `missing_codes`: empty means none are set, so codes count as answers.
- `may_identify`: names, phones and the like. Its numbers are left out.

**Without a form** (`dictionary` is `null`), the questions, units, skip logic and
`may_identify` are unknown, apart from locations. Ask for the questionnaire. Until you
have it, column names are only hints: ask about the ones you would use, and treat any
column that could identify someone as if it were marked.

### 2. Ask what the data can't say

Ask few questions, together, with your best guess for each:

1. What is the survey about, and which 5 to 10 questions matter most to the results?
2. Which codes mean "don't know" or "refused"?
3. For the numbers that matter: what would be surprising, and what is impossible?
   Give the unit and the range seen so far. If the same amount appears in several units,
   such as acres and hectares, ask which one was answered and check only that one.
4. How many interviews are expected, and is there a backcheck?

### 3. Set up the report, if there is none

`datasure report add --help` lists the columns. Use `--dry-run` first. Enumerator, date
and ID make most checks useful.

### 4. Propose the rules

Show one table and wait for an answer:

| Column | Check | Rule | Why | Would flag today |
| --- | --- | --- | --- | --- |

**Which columns get a rule.** Fewer is better. Start with the questions the person
named, then those that decide who is asked what. Leave out IDs, codes, notes, choices
stored as numbers, and tick boxes, which hold only 0 and 1.

**Missing codes come first.** Until they are set, `-99` counts as an answer and gets
flagged, so the counts of every other rule are wrong.

**Would flag today.** Don't estimate it: put the rules in a setup file and test it, as in
step 5. Testing changes nothing, so do it before you show the table.

**Limits (constraints).**

- **Soft limits by default**, for what is surprising: "above 50 acres, ask".
- **Hard limits only for the impossible**: a negative area, or more adults than people.
- No limit is better than one without a reason.

**Outliers.** They compare each answer with the others, so they need no limits.

- Good for amounts: area, income, yield, time. Poor for counts with few values, and
  where most answers are zero: anything else gets flagged.
- The usual rule is IQR with 1.5. Amounts with a long tail, such as income, flag many
  honest answers at 1.5; try 3.
- They need about 20 answers. With less, use limits.

**GPS.** The usual method always flags about 10% of the points, even if all are right.
Say so, and look at the scores rather than the count. Ask whether the villages are far
apart, which is normal and looks like an outlier.

**Backchecks.** Choose questions whose true answer doesn't change between visits.

- Category 1: facts that can't change (age, sex). A difference suggests that the
  interview didn't happen as reported.
- Category 2: questions that need skill to ask. A difference suggests training.
- Category 3: questions that may be unstable or unclear. A difference suggests the
  question. These are the usual meanings; confirm that the study uses them.
- Recalled numbers will differ a little. **The OK range doesn't lower the error rate**
  in this version: a difference inside it still counts. Say so, and judge the size
  of the differences.

**Enumerators.** Compare each with their team, over many interviews. Never judge one
person by a single answer.

### 5. Test, show, save

Rules go in a setup file. The format is in
[references/setup-file.md](references/setup-file.md).

```bash
datasure project export -p "NAME" -o setup.json
# edit setup.json: only the rules you agreed on
datasure project apply setup.json -p "NAME"
```

Without `--yes`, `apply` runs everything on a copy and changes nothing. If it finds a
problem, fix the file; don't work around it. It then prints how many answers each check
flags in each column, before (`was`) and with the file (`now`). Check that every rule you
wrote does what you meant, show the person the table, and ask.
Only after a clear yes:

```bash
datasure project apply setup.json -p "NAME" --yes
datasure report show "REPORT" -p "NAME"
datasure open -p "NAME"
```

`--yes` needs the app closed, and prints how to undo it.

### 6. Check that the rules are useful

Use the counts per column from the test. The number for Outliers in `report show` can be
higher: an answer that is an outlier and breaks a limit counts twice there. The numbers
here are rules of thumb:

- **More than about 1 in 20 answers flagged:** the rule is probably too tight, or the
  question is confusing. Loosen it or ask; don't keep it because it "works".
- **Nothing flagged:** fine for a hard limit. For the others, check that the rule
  isn't too wide.
- **Flags all from one enumerator or area:** worth telling the person first.

Give the person a short summary: the rules, their reasons, what each flags today, and
what you weren't sure about. Suggest looking again after about 50 interviews, and when
the form changes.

## Starting from a pilot

Agree on the rules on the pilot project, then use its file on the main one:

```bash
datasure project export -p "Pilot" -o pilot-setup.json
datasure project apply pilot-setup.json -p "Baseline"
```

The datasets need the same names in both projects. `apply` keeps the main project's
data and names any column that no longer exists. Review the limits again: they were
chosen for the pilot's sample.
