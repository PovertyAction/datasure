# DataSure User Guide

Version 1.2 - Comprehensive Guide to Survey Data Quality Management

---

## Table of Contents

1. [Introduction](#introduction)
2. [Getting Started](#getting-started)
3. [Step-by-Step Workflow](#step-by-step-workflow)
   - [Step 1: Start Here](#step-1-start-here)
   - [Step 2: Import Data](#step-2-import-data)
   - [Step 3: Prepare Data](#step-3-prepare-data)
   - [Step 4: Configure Checks](#step-4-configure-checks)
   - [Step 5: Review Reports](#step-5-review-reports)
   - [Step 6: Correct Data](#step-6-correct-data)
   - [Step 7: Replication Package](#step-7-replication-package)
4. [Quality Check Reports](#quality-check-reports)
5. [Demo Mode](#demo-mode)
6. [Best Practices](#best-practices)

---

## Introduction

**DataSure** is an IPA (Innovations for Poverty Action) Data Management System designed for comprehensive survey data quality monitoring. It helps field researchers, data managers, and survey teams identify and resolve data quality issues in real-time through automated high-frequency checks (HFCs).

### What DataSure Does

- **Import** survey data from multiple sources (SurveyCTO, CSV, Excel, JSON, Stata)
- **Prepare** and clean data with transformation tools
- **Configure** customizable quality check parameters
- **Analyze** data with 9 specialized quality check modules
- **Report** comprehensive quality metrics and visualizations
- **Correct** data issues with tracking and audit trails
- **Export** a replication package (Stata or Python scripts) that reproduces your full data pipeline

### Key Features

- **9 Quality Check Modules**: Summary, Progress, Duplicates, Missing Data, Outliers, Enumerator Stats, Descriptive Stats, Back Checks, GPS Checks
- **Real-time Monitoring**: Track data collection progress and quality as surveys are submitted
- **Interactive Visualizations**: Charts, tables, and heatmaps for easy interpretation
- **Audit Trails**: Complete tracking of all data corrections and modifications
- **Demo Mode**: Guided tutorial with sample household survey data
- **Replication Package Export**: Generate Stata or Python scripts that reproduce your complete data pipeline for sharing or archiving. For a dataset with a data dictionary (built from a SurveyCTO form, or your own template) the package also holds it to share with PIs: each variable's label, choices and relevance, with summary stats counted only where the variable was asked

---

## Getting Started

### System Requirements

- Modern web browser (Chrome, Firefox, Safari, Edge)
- Minimum 4GB RAM
- Internet connection (for SurveyCTO integration)
- Python 3.11+ (only required when installing via pip; uv manages Python automatically)

### Installation

```bash
# Install via uv (recommended)
uv tool install datasure

# Or pip
pip install datasure

# Launch the application
datasure
```

The application will open in your default web browser at `http://localhost:8501`.

### First Time Setup

1. **Launch DataSure**: Run the `datasure` command
2. **Choose Demo Mode** (recommended for first-time users):
   - Click "Start Demo" on the welcome screen
   - Follow the guided 7-step tutorial
3. **Or Create New Project**:
   - Click **+ New Project**
   - Enter a project name and click **Create Project**
   - Begin importing your data

---

## Step-by-Step Workflow

DataSure follows a 7-step workflow for complete data quality management:

### Step 1: Start Here

**Purpose**: Project selection and initialization

**What You'll Do**:

- Create a new project or select an existing one
- Access the demo mode (recommended for new users)
- View project dashboard and navigation

**Demo Scenario**:
You're working with household survey data from rural communities in India, including demographics, income, land ownership, and living conditions data.

**Key Actions**:

- **+ New Project**: Enter a descriptive project name, or start from a
  configuration file (see [Copying a Project's Setup](#copying-a-projects-setup))
- **Select Existing Project**: Choose from previously created projects
- **Start Demo**: Launch the interactive tutorial with sample data

#### Copying a Project's Setup

To reuse a project's setup, open **More** on its project card and choose
**Export configuration**. In the dialog that opens, choose what to include and
click **Download configuration** to save a configuration file. To use it,
choose **From a configuration file** when you create a new project, or choose
**Update from configuration** under **More** on an existing project. The
**DataSure Demo** row has an **Export** button that opens the same dialog.
Applying a configuration file exported from the demo rebuilds the demo data,
so it needs no file or sign-in.

The configuration file includes:

- Your import sources, without passwords, private keys or file paths. You
  sign in to SurveyCTO again and pick the local files on the computer doing
  the import. A SurveyCTO form that was downloaded with a private key is
  marked as encrypted, so the import asks for its key.
- Prep steps.
- Check pages, with their settings and check tables: duplicate, outlier, GPS
  and back check columns, Descriptive Stats column selections, and back check
  mismatch attributions.
- Missing codes.
- Corrections.
- The Summary Report settings that turn on Project Overview.

It does not include survey data or remembered filters.

Corrections and back check mismatch attributions are record-level decisions:
they apply to particular submissions rather than to the setup. The **Include
record-level decisions (corrections and backcheck attribution)** option in the
export dialog is ticked by default. Untick it to share only the setup, for
example when starting a new survey round with the same checks. The file then
has no corrections or attributions, and it imports the same way.

When you import a configuration file:

- Each SurveyCTO server has its own sign-in form. Once you sign in to a
  server, each of its forms shows:
  - **Private key file**, for a form marked as encrypted. **Import** stays
    off until every one has a `.pem` file that exists, and the forms still
    missing a key are named next to the button.
  - **Private key file (optional)**, for a form the file doesn't mark but
    the server says is encrypted. Without the key, only published fields are
    downloaded.
  - **Also save a copy to** (optional). Leave it blank, or enter a file path
    in a folder that exists.
- Before anything else is set up, each private key you entered is tested on
  the form's most recent submissions. If a key doesn't decrypt its form,
  nothing is imported: the form is named and you can fix the key and try
  again. If a form has no submissions yet, its key is kept with a note that
  it couldn't be tested.
- **Update from configuration** only asks about the datasets it adds. A
  dataset whose alias the project already uses is skipped.
- A check page is only created when the project has no page with that name
  and the page's dataset was imported. A skipped page is listed after the
  import, and an existing page keeps its own settings and check tables.
- Missing codes are merged with the project's own. A code with the same label
  as one in the project replaces it; the project's other codes are kept.
- The Summary Report settings apply when the project has none of its own.
  If it already has a title, description or Project Overview turned on, it
  keeps them, and the file's included pages are added to its own. The
  file's breakdown columns are used for pages that have none, and the higher
  of the two suppression thresholds is kept.
- A configuration file exported by an older version of DataSure has no check
  tables or missing codes. It still imports, with a warning, and you set
  those up again by hand.
- Whatever the file contains is applied without asking. An attribution for a
  submission that isn't in the imported data is kept but has no effect.

---

### Step 2: Import Data

**Purpose**: Load survey data from various sources

**What You'll Do**:

- Connect to data sources
- Import survey and backcheck datasets
- Preview imported data
- Verify data structure

#### The Import Page

The page lists every dataset in the project. From top to bottom it has:

- **Add dataset**: the button next to the page title. It opens a step-by-step
  dialog
- **Connections**: your saved SurveyCTO servers. This section is open while
  nothing is connected, and folded away with a one-line summary once a
  server is saved
- **Datasets**: one row per dataset, showing its source, where it comes from,
  how many rows it has and when it was last loaded
- **Load data**: imports the datasets, with a line saying what it will do,
  for example "Loads 3 datasets · refreshes 2 from source"
- **Preview**: a look at one imported dataset

A new project shows a short message telling you to add a connection or a
dataset first.

**Naming rules.** Dataset aliases and check page names follow the same rules:

- Start with a letter
- Use only letters, digits, spaces, underscores (`_`) and hyphens (`-`)
- Use at most 20 characters
- Don't reuse a name that differs from an existing one only in case, spaces
  or hyphens. `Baseline 1`, `baseline-1` and `baseline_1` count as the same
  name, so DataSure rejects the second one and names the existing one it
  clashes with

#### Connections

Save your SurveyCTO sign-in once per server:

1. Open **Connections** and click **Add connection**
2. Enter:
   - **Server name**: The name of your SurveyCTO server, for example
     `myserver` for `myserver.surveycto.com`
   - **Email address**: Your SurveyCTO account email
   - **Password**: Your SurveyCTO password (stored securely in your OS
     keyring, never written to disk)
3. Click **Connect & Save Credentials**

**Remove connection** deletes a saved sign-in, including the password in your
OS keyring. **Keyring diagnostics** checks that DataSure can store passwords
on this computer, with tips if it can't.

Local files need no connection.

#### Adding a Dataset

Click **Add dataset**. The dialog has four steps, and **Back** returns to the
previous step without losing your answers. Nothing is saved until you
confirm the last step.

1. **Source**: choose **SurveyCTO** or **Local file**
2. **Connection**: say where the data is (see below)
3. **Dictionary** (optional): choose the dataset's data dictionary, with the
   same controls as the Dictionary dialog (see
   [Data Dictionaries](#data-dictionaries)). The dataset isn't loaded yet,
   so the template is checked on its own, and the template you can download
   is blank
4. **Review**: check the summary, then click **Add dataset**

Adding a dataset only puts it on the list. Click **Load data** to import it,
so you can add several datasets and load them together.

**SurveyCTO forms.** Choose the saved server and the form, then set:

- **Alias**: A short name for the dataset (see **Naming rules** above).
  DataSure suggests one from the form title
- **Private key file** (encrypted forms only): the path to the form's `.pem`
  key. Without it, only published fields are downloaded
- **Also save a copy to** (optional): a file path for a copy of the data. The
  folder must already exist
- **Download media** (optional): download images, audio and other files

If no server is saved yet, the step asks you to add one under
**Connections** first.

> **Note**: Each refresh downloads every submission again, so refreshing a
> large or encrypted form takes about as long as the first import. Your data
> is complete either way. See [KNOWN_ISSUES.md](../KNOWN_ISSUES.md)
> (KI-015).

**Local files.** DataSure reads the file from where it is on your computer,
so you enter its path rather than uploading it. Enter:

- **Alias**: A short name for the dataset (see **Naming rules** above)
- **File path**: The file's full path, for example `C:/data/survey.dta`.
  Supported formats: .csv, .xlsx, .json, .dta (Stata), .parquet. Save legacy
  Excel (.xls) files as .xlsx first

DataSure checks the path as you type: it says whether the file exists and
whether its type is supported, and lists the sheets of an Excel file so you
can pick one. The file is read again from that path each time the dataset is
refreshed, so keep it in place; a synced folder works well.

#### Working with the Dataset List

Each row shows the dataset's dictionary as a badge: **Auto**, **Auto +
template**, **Template** or **None**. A dataset with no dictionary has an
**Add one** shortcut beside its badge, which opens the Dictionary dialog.

Each row has three switches:

- **Refresh**: download or re-read the dataset from its source on the next
  **Load data**. Turn it off to keep the copy already imported
- **Load**: include the dataset when you click **Load data**
- **Media**: download media files with a SurveyCTO form. It's switched off
  and greyed out for local files, which have no media

Switches are saved as soon as you change them and take effect on the next
**Load data**. Refresh only matters for datasets marked Load.

When a project has more than 8 datasets, a **All / SurveyCTO / Local** filter
appears above the list.

The **⋮** menu on each row has:

- **Edit**: opens the same dialog, filled in with the dataset's settings. The
  alias and source can't be changed. Saving a SurveyCTO dataset turns its
  Refresh and Load back on
- **Dictionary**: opens the Dictionary dialog (see
  [Data Dictionaries](#data-dictionaries))
- **Remove**: asks first, then deletes the dataset's settings, its
  imported, prepared and corrected data, its dictionary template and any
  stored SurveyCTO form definitions. The source file or form isn't changed

#### Data Dictionaries

A data dictionary describes each variable: its label, type, choice list,
when it's asked (relevance) and whether it holds personal information (PII).
It appears in the preview's **Dictionary** tab and, for every dataset that
has one, in the replication package.

Each dataset has one of these modes:

| Mode | For | What the dictionary is |
| --- | --- | --- |
| **Auto** (default) | SurveyCTO forms and Stata (.dta) files | Built by DataSure from the form, or from the file's variable and value labels |
| **Auto + template** | SurveyCTO forms and Stata (.dta) files | Auto, with your template on top |
| **None** (default) | Other local files | No dictionary |
| **Template** | Other local files | Your template |

**The Dictionary dialog** (from the row's **⋮** menu or **Add one**) has:

- the mode
- **Download pre-filled template**: an Excel workbook filled in with the
  dataset's current dictionary. For a local file without a dictionary, it
  lists the columns and the type DataSure infers for each; for a Stata
  (.dta) file it also holds the file's variable and value labels. Edit it
  and upload it back. When you add a dataset, before its data is loaded,
  the template is filled from the file, or for a SurveyCTO form from the
  form's questions, labels and choices. It lists each form question once,
  such as `tools` or `plot_size`, and that row applies to all the question's
  columns. If DataSure can't read the file or form, the template starts
  blank and the dialog says why
- **Template**: the upload, for Auto + template and Template
- the check report: every problem in the template at once, each with its
  sheet and row
- a preview of the dictionary you'll get
- **Save**, which stays disabled while the template has errors

**Template columns.** The **Variables** sheet has one row per variable:

| Column | What it holds |
| --- | --- |
| `variable` | Required. The column name, exactly as in the data |
| `label` | What the variable holds |
| `type` | The type, as in SurveyCTO: `text`, `integer`, `decimal`, `select_one`, `date`... |
| `choices` | The name of the variable's list in the Choices sheet |
| `relevance` | When the variable is asked, in SurveyCTO syntax, such as `${consent} = 1`. Summary stats count only the rows where it holds, with the project's missing codes counted apart from the answers |
| `pii` | `yes` or `no`. Overrides DataSure's rule-based PII flag |
| `pii_action` | What a de-identified replication package does with the variable: `keep`, `drop`, `mask`, `hash`, `code` or `text` (see [PII Review](#pii-review)). A choice made in the PII review replaces it |

The **Choices** sheet (optional) has one row per code: `list_name`, `value`
(the code stored in the data) and `label`.

In a SurveyCTO dataset, `relevance` names questions, as the form does: write
`${plot_size} > 0`, not `${plot_size_1} > 0`. A relevance can only name a
question in the same repeat as the variable, or outside any repeat.

**Auto + template rules.** The template is laid over the form's dictionary,
cell by cell:

- A blank cell keeps DataSure's value, and a filled cell replaces it
- A variable the template leaves out keeps DataSure's row
- A list in the Choices sheet replaces DataSure's list of the same name
- A row for a question, such as `tools` or `plot_size`, applies to each of
  its columns that has no row of its own
- A `type`, `choices` or `relevance` you change on one column of a question
  applies to all its columns, such as every repeat instance (`plot_size_1`,
  `plot_size_2`) or every option of a select_multiple (`tools_1`, `tools_2`)
- The Dictionary tab marks each value that came from your template in its
  **from_template** column. A cell you leave as DataSure filled it isn't
  marked, so uploading the pre-filled template unchanged gives the same
  dictionary

**What the check reports.** Errors block **Save**:

- the Variables sheet, or its `variable` column, is missing
- the template has no variables and no lists
- a variable is listed twice
- a variable uses a choice list that isn't defined (a list from the form
  counts as defined)
- two columns of the same question are given different types, lists or
  relevance
- a code is repeated within a list
- a list a numeric variable uses has a code that isn't a number (a
  select_multiple's option columns hold 0 or 1, so they don't count)

Warnings allow saving:

- a variable isn't in the data or the form. Auto + template leaves it out;
  a Template keeps it, without summary stats
- a `type` DataSure doesn't know. It's kept as written
- a `relevance` DataSure can't read, or that names a variable not in the
  data (for a SurveyCTO dataset, a question not in the form or in a repeat
  that doesn't enclose the variable). Summary stats count every row for that
  variable
- a `pii` value other than yes or no. DataSure ignores it
- a `pii_action` DataSure doesn't know. DataSure ignores it

**New form versions.** The dictionary always uses the latest form version
DataSure has stored, and your template is applied again by variable name.
If a variable in your template no longer exists, the Dictionary tab and the
Dictionary dialog say so.

#### Loading Data

**Load data** imports every dataset marked Load. A status box shows which
dataset is loading and what it's doing, for example "Loading 2 of 4:
household_survey · downloading from SurveyCTO", with a bar for the whole
batch. Media files show their own bar while they download.

While data loads, the app stays on the Import page: the page menu and the
page's other buttons are hidden until the load finishes, so nothing can stop
it partway through a dataset. Don't refresh or close the browser tab during a
load, as that still stops it.

As each dataset finishes, the box adds a line for it:

- a SurveyCTO form shows its rows and how many are new, for example
  "1,284 rows (38 new) · 12 s"
- a local file shows its rows and says it was re-read from the file
- a dataset with Refresh off keeps the copy already imported
- a dataset that fails shows why, for example a sign-in or file problem.
  The other datasets still load, and the failed one keeps its last
  imported copy
- a dataset that loaded but needs attention shows a warning, for example
  when its prep and corrections couldn't be rebuilt from the new data. Its
  Prep and Correction pages may still show the previous import until you
  load it again

The box ends with a summary, such as "Loaded 3 of 4 datasets · 1 failed".
It stays open when something failed or needs attention, and folds away when
everything loaded.
The rows above then show the new last-loaded times.

#### Preview Imported Data

Pick an imported dataset under **Dataset** to see:

- **Data metrics**: Total rows, columns and the share of missing values
- **Data**: the imported data
- **Dictionary**: the dataset's data dictionary in its mode, with
  **Download dictionary (.xlsx)**. Values from your template are marked in
  the **from_template** column. A dataset with no dictionary points you to
  its menu

**Demo Data Includes**:

- **Survey Data**: 132 household survey responses
- **Backcheck Data**: 30 quality control validation records

Both datasets contain realistic data quality issues including:

- Missing data patterns
- Duplicate household IDs
- Inconsistent income reporting
- Missing demographic information

---

### Step 3: Prepare Data

**Purpose**: Clean and transform data for analysis

**What You'll Do**:

- Transform columns (dates, text, numeric)
- Add calculated columns
- Remove problematic data
- Apply preparation steps to multiple datasets

#### Choosing a Dataset

The buttons at the top of the page list your imported datasets. They wrap onto
more lines on projects with many forms. Only the selected dataset's
preparation steps, Change Log and preview load, so the page responds quickly.

- A dataset with no imported rows is muted and marked **not set up**.
  Selecting it explains what to import on the Import Data page.
- The selected dataset is part of the page address, for example
  `...?dataset=demo_survey`, and the page reopens on it next time.
- Every dataset stays available on Configure Checks, including datasets you
  never opened here.
- **Columns to show**, under **Preview Prepared Data**, limits the preview to
  the columns you pick. Your choice is remembered for each dataset, and
  **Reset filters** beside the preview header clears it.

#### Data Preparation Actions

##### Transform Column

Convert or modify existing column data:

**Available Transformations**:

- **String to Datetime**: Convert text dates to date format
  - Example: "2025-01-15 10:30:00" → datetime object
- **String to Uppercase**: Convert all text to uppercase
- **String to Lowercase**: Convert all text to lowercase
- **Extract Pattern**: Extract specific patterns from text
  - Example: Extract phone numbers, IDs, codes
- **Mathematical Operations**: Add, subtract, multiply, divide numeric values
  - Example: Calculate age from birth year
- **To String**: Convert a number, date, datetime or true/false column to
  text, keeping its name, so you can use it in **concat**
  - Whole numbers lose a trailing `.0` (`12.0` becomes `"12"`); other
    decimals are kept (`12.5` becomes `"12.5"`)
  - Dates become `YYYY-MM-DD`, datetimes `YYYY-MM-DD HH:MM:SS.ffffff`, and
    true/false becomes `"true"`/`"false"`
  - Missing values stay missing
- **To Number**: Convert a true/false column to whole numbers, keeping its
  name: true becomes `1` and false becomes `0`
  - Missing values stay missing
  - DataSure keeps true/false columns as they are when you import data. Use
    this step when you want them as 0/1, for example to use them in numeric
    checks

**Steps**:

1. Select the dataset
2. Click "Add data prep step"
3. Choose "Transform Column"
4. Select column to transform
5. Select transformation function
6. Configure parameters (if applicable)
7. Click "Add" to apply
8. Review transformed data

##### Add Column

Create new calculated or derived columns:

**Use Cases**:

- Add unique identifiers (UUID, sequential IDs)
- Calculate fields (total income, household density)
- Generate summary statistics
- Create categorical groupings
- Build a composite ID or full name by joining text columns (**concat**)
- Keep a column's original values next to a transformed version
  (**copy of column**)

**Steps**:

1. Click "Add data prep step"
2. Choose "Add Column"
3. Choose a method
4. Enter new column name
5. Define calculation or value
6. Click "Add"

**Column names**: a new column can have any name except one that is already
a column in the dataset. Upper and lower case don't count as different, so
`Age` is taken if the dataset has `age`. Adding a column never overwrites one:
the name box explains the clash and **Add** stays disabled until you change
the name. Steps you saved in earlier versions keep working when your steps are
re-applied, even if they replaced a column. A **copy of column** step whose
name is now taken, for example after a re-import adds a column with that name,
fails and appears in the re-apply failure notice.

Stata has stricter rules for names. If a name breaks them, the replication
package gives the column a Stata name instead; see
[Stata variable names](#stata-variable-names).

**Copying a column (copy of column)**:

1. Choose the **copy of column** method.
2. Select the column to copy.
3. Keep the suggested name, `<column>_copy`, or type another one.

The copy is placed right after the column it copies. It has the same values,
data type and missing values. To keep the original values next to a
transformed version, copy the column, then transform the copy. In the
replication package the step becomes `clonevar` followed by
`order ..., after(...)`. If a re-import removes the copied column, the step
fails with a message naming it, and the rest of your steps still run.

**Joining text columns (concat)**:

1. Choose the **concat** method.
2. Select two or more text columns in the order they should appear. Only text
   columns are listed: convert numbers or dates with the **To String**
   transform first.
3. Choose a separator: **None**, **Space**, **Comma**, **Underscore**,
   **Hyphen**, or **Specify** to type your own. A typed separator is used
   exactly as entered, including spaces.

For example, `region`, `district` and `hhid` joined with **Underscore** give
`R01_D05_123`. A missing value counts as empty, so the other values still
join. The new column is missing only when every selected value is missing.
If a re-import makes a selected column missing or no longer text, the step
is skipped and the rest of your steps still run.

##### Remove Column/Row

Delete unnecessary or problematic data:

**Remove Column**:

- Select columns to delete
- Useful for PII removal, irrelevant fields

**Remove Row**:

- Filter rows based on conditions
- Remove incomplete surveys
- Filter out test submissions

**Steps**:

1. Click "Add data prep step"
2. Choose "Remove Column" or "Remove Row"
3. Select column(s) or define row filter
4. Click "Add"

##### Rename Columns

Rename columns either **by name** (the default) or **by pattern**. Every
rename form shows a live preview of each old → new name before you add the
step. A renamed column keeps its place in the dataset.

**By name**: pick one column to rename. The **New name** box starts with the
column's current name, so you can edit it rather than retype it. To rename
several columns, add one step for each, or use a pattern.

**By pattern** has three types:

- **Wildcard**, as in Stata's `rename`: `*` matches any run of characters
  (including none) and `?` matches exactly one character. The old pattern
  must match the whole name. Each `*` or `?` in the new pattern is filled, in
  order, with what the old pattern's wildcards matched, so both patterns need
  the same number of wildcards. When a name could match in more than one way,
  earlier `*`s take as much as they can. Stata's `#` and `=` aren't supported.
  Examples:

  | Old pattern | New pattern | Renames |
  | --- | --- | --- |
  | `x*` | `y*` | `x1` → `y1`, `x_b` → `y_b` |
  | `*_old` | `*_new` | `age_old` → `age_new` |
  | `grp_*` | `*` | `grp_age` → `age` |
  | `*` | `*_r` | every column, `age` → `age_r` |
  | `q?` | `Q?` | `q1` → `Q1`, but not `q10` |
  | `q*_*` | `*_q*` | `q1_a` → `a_q1` |

- **Change case**: make names lowercase or uppercase. To change only some
  columns, give a wildcard filter such as `Q*`; the default `*` means every
  column. Names that are already in that case aren't counted as renamed.
- **Regex**: a Python regular expression matched against the whole name, so
  `q1` renames `q1` but not `q10` or `aq1`. The replacement can use `\1`,
  `\2` and so on for the regex's groups. For example, `q(\d+)_(\w+)` with
  replacement `\2_q\1` renames `q1_age` to `age_q1`. A regex that can't be
  used is explained under the form.

**Add** stays disabled until the preview has at least one rename and no
problems. A problem is shown on its row: a new name that is already a column
that isn't renamed, two columns given the same new name, or an empty name.
Upper and lower case don't count as different, so `age` clashes with `Age`.

**When your steps are re-applied** (for example after a new import):

- A **by name** step renames the columns that still exist. If some are gone,
  they are skipped and the step's log entry lists them; when none are left,
  the step fails.
- A **by pattern** step is matched again, so a column added by a later form
  version, such as a new `x_5` for the pattern `x_*`, is renamed too. A
  pattern that matches nothing fails.
- A step whose new names would clash with a column, or be empty, fails and
  names the columns involved. Re-applying never overwrites a column.

The log entry shows the renames each run actually made.

**Columns used by checks or corrections**: if a column you rename is used by
a check page's settings (such as the survey ID, enumerator, duplicate or GPS
columns, or Progress's Target source columns in a tracking dataset) or by entries in the correction log, clicking **Add** lists those
uses in a warning in the same dialog before the step is added. Choose **Rename anyway** to go ahead or **Cancel**
to stop. DataSure doesn't update those settings or corrections for you, so
update them afterwards. Renames that touch no such columns add the step
straight away.

**In the replication package**, each rename step becomes one
`rename (old …) (new …)` line in `prepare_data.do`, using the renames the
step last made. Pattern steps also get a comment showing the pattern. A new
name Stata can't use is written as its Stata name; see
[Stata variable names](#stata-variable-names).

#### PII Review

**PII review** lists every column of the dataset
with what flagged it as personal information and what a de-identified
replication package does with it. It never changes your data in DataSure:
the actions apply when a package is built (see
[Step 7](#step-7-replication-package)).

The top of the dialog says where the dataset stands: how many flagged
columns are masked by default, whether indirect identifiers were reviewed,
and what happens to GPS coordinates. A line marked with an error icon needs
you. The Replication page shows the same lines before you build. Each tab
has its own **Save**; the dialog stays open and the lines update.

A column is flagged by:

- your data dictionary: the form's PII rules, or a template's `pii` column
- its name (`resp_name`, `phone`, `telefono`, `address`...)
- its values: emails, phone numbers, payment card numbers, IBANs, US Social
  Security numbers, IP addresses and links
- for a SurveyCTO dataset, being a text question that no scan has read yet

Click **Scan for PII** to save what the scan finds. Choose an **Action** per
column and click **Save**:

| Action | What the package holds |
| --- | --- |
| `(default)` | A flagged column is masked; any other is kept |
| `keep` | The column as it is |
| `drop` | No column |
| `mask` | A label, such as `[PERSON]`, in place of every value |
| `hash` | A pseudonym per value, such as `PERSON_3fa1b9c2`, the same each time the package is built, so counts and joins still work |
| `code` | A numbered code per value, named after the column, such as `RESP_NAME_001` |
| `text` | The value with the names, phone numbers and emails found inside it replaced by labels. For free-text answers |
| `study id` | A new study ID per value, shared by every dataset of the project (see [Study IDs](#study-ids)). For identifiers |

Missing values stay missing. Identifier columns always get study IDs: this
is not a choice.

**Names and places in text.** Out of the box, the scan and the `text` action
find what follows a pattern. To also find names and places, install DataSure
with the `pii` extra (`uv tool install "datasure[pii]"`), then click
**Download model** in the dialog (about 1.2 GB, once, from Hugging Face).
The model runs on your computer; no data leaves it.

##### Indirect identifiers

Some columns identify nobody on their own and somebody together. A dataset
that says someone is a pediatric nurse, aged 30 to 39, living in a named
county says little, until one of the three such nurses in that county was
born abroad: her record is now the only one of its kind. Columns like these
are **quasi-identifiers**.

On the **Indirect identifiers** tab:

1. Choose the **columns that identify together**. DataSure suggests columns
   by name (age, sex, occupation, village, district...); add and remove as
   you know the data. The suggestion is not checked by a package until you
   click **Save**.
2. Set **k**, the fewest records that must share a combination of values
   (5 by default). DataSure shows how many records are below k and how many
   of them each quasi-identifier accounts for. Only counts are shown.
3. Reduce the risk:

   | Group values | What it does |
   | --- | --- |
   | `bins` | Bands of the width you give: with 10, age 34 becomes `30-39` |
   | `top-code` | Everything at or above the value becomes one group: `80+` |
   | `bottom-code` | Everything at or below the value becomes one group: `<=18` |
   | `month`, `year` | A date keeps only its month (`2026-01`) or year |

   **Blank values in the records that are still too few alike** then blanks
   quasi-identifier values in the records below k, and in enough similar
   records that a blank does not single anyone out. It can blank more than
   strictly needed, so group values first.
4. Click **Save**.

A de-identified replication package applies these settings to the raw,
prepared and corrected data, blanking the same values of a record in all
three, so the files can't be joined to put it back together. It is **not
built while records remain below k** in any of them, unless you tick
**Export anyway** on this tab, which records your Reviewer name and the time
and repeats them in a warning on every build. Changing the
quasi-identifiers, k or the rules asks you to accept again, and accepting
needs a Reviewer name. The figures on the tab are for the prepared data; the package
checks the corrected data.

With the `pii` extra's model installed, the `text` action also replaces
indirect identifiers written in free text (occupation, family relationship,
organization, health facility, event) with their label, such as
`[OCCUPATION]`, which keeps what kind of thing was said. The model was not
trained for this task, so read a sample of the result.

##### GPS

Coordinates identify a household as surely as its address. Until you choose
otherwise, coordinate columns are masked like any other flagged column. On
the **GPS** tab, choose the **Latitude column** and **Longitude column** and
what a de-identified package does with the point:

- **Displace each point**: move it a random distance in a random direction,
  as the DHS Program displaces its survey clusters. An urban point moves up
  to 2 km; a rural point up to 5 km, and 1 in 100 rural points up to 10 km.
  Choose the **Urban or rural column** and the values that mean urban, or
  say that every point is rural or urban. You can change the distances.
- **Replace with the centre of a grid cell**: every point in a cell of the
  size you choose gets the same coordinates.

The tab shows an estimate, from the first 2,000 rows, of how many points
move and, for displacement, the median and longest move. A coordinate
column chosen here can't also be a quasi-identifier. If a preparation step
removed one of the two columns, the other is blanked in the package. A record moves the same way in the raw, prepared and corrected
data and on every export, so several exports can't be averaged to find the
true point. Corrections on the coordinate columns are left out of the
package. Other GPS columns, such as accuracy and altitude, stay under the
**Direct identifiers** tab.

**Staying inside a district.** Install DataSure with the `spatial` extra
(`uv tool install "datasure[spatial]"`) to upload **Administrative
boundaries** as GeoJSON (WGS 84). A displaced point then stays in the unit
it was in, so it still matches district-level data. A point that can't be
kept in its unit is removed and counted in a warning; a point outside every
unit moves freely and is counted on the tab.

Displacement follows the method of the DHS Program and of the World Bank's
[Spatial-Anonymization](https://github.com/worldbank/Spatial-Anonymization)
tool. It lowers the precision of every analysis that uses distances, so say
in your documentation that the coordinates were displaced.

##### Study IDs

A de-identified package never holds your original identifiers. Identifier
columns keep their names and get **new study IDs** in the raw, prepared and
corrected data, the correction log and the scripts:

- a study ID is `S` and eight random digits, such as `S48392017`. It is
  always text and always the same length
- it is random: not derived from the original value and tied to no sort
  order
- the same original value gets the same study ID on every export, so
  packages agree and later survey rounds can be linked

**Links between datasets stay intact.** Study IDs belong to the project, not
to one dataset. Take a household survey, its household roster and an
individual-level dataset: household `101` gets one study ID, and every
dataset that holds household `101` shows that same study ID, whichever
package you build first. A join that worked on the original IDs gives the
same rows on the study IDs.

DataSure decides which columns hold the same identifier by their **ID
group**:

- the key and the ID column set on any check page of the project form a
  group named after the column. A column of that name in any other dataset
  joins the group, so the roster's `hhid` follows the household survey's
  `hhid` with nothing to set
- `PARENT_KEY`, the link from a repeat group's rows to their submission,
  always joins the `KEY` group
- `101`, `"101"`, `101.0` and `101` followed by a space are the same value
- **a column with another name needs you**: if the individual-level dataset
  calls the household ID `household`, open its PII review and pick `hhid`
  in the **ID group** column of that row, which lists the project's groups.
  This sets the `study id` action
- a column whose name marks it as an identifier, such as `nationalid`,
  gets study IDs of its own group unless you choose another action

If DataSure cannot give a value its study ID, it builds no package and says
why. It never ships a package with a broken link or a leftover original ID.

Two limits to know:

- a composite ID is one value. Member `101-2` gets a study ID, which no
  longer shows that the member belongs to household `101`. Keep the
  household ID as its own column in every dataset that needs it
- an ID column you kept under another name and did not put in a group is
  treated as any other column. Check the **ID group** column of each
  dataset before sharing

**The crosswalk.** The link between the original identifiers and the study
IDs stays in the project and is never put in a package. Under **Study ID
crosswalk: back up or restore** on the Replication page, above the build
button, you can:

- download it, to re-identify a package or to carry the study IDs to
  another computer. Keep it encrypted with the rest of the project's PII,
  never with the de-identified data
- restore a saved one, **before** building packages in a new or re-created
  project. Without it, the new project draws new study IDs, and its packages
  no longer link to those you already shared. A restore that disagrees with
  the project's study IDs is refused

Back the crosswalk up as soon as you have shared a package. Create the final
package once respondents are matched across survey waves, as IPA's protocol
asks.

A de-identified package also leaves the reviewer names out of
`correction_log.csv`.

##### What DataSure covers, and what stays with you

The PII review follows IPA's
[data anonymization](https://data.poverty-action.org/data-quality/data-anonymization.html)
protocol ("Use new UID in deidentified dataset") and J-PAL's
[data de-identification](https://www.povertyactionlab.org/resource/data-de-identification)
guide:

| Guidance | In DataSure |
| --- | --- |
| Replace the original unique identifier with a new one | Study IDs, always, in every de-identified package |
| Datasets stay linkable after de-identification | One crosswalk per project: the same value gets the same study ID in every dataset |
| IDs assigned at random, fixed length, not derived from other IDs | Study IDs |
| Keep the crosswalk encrypted with the PII | Kept in the project, downloaded only on request. **You** store it encrypted |
| Remove direct identifiers (names, contacts, ID numbers) | Flagged columns are masked unless you choose another action |
| Search variable names, labels and string values | Column names, the data dictionary and value patterns; names in text with the `pii` extra |
| Review free text, keep what is useful | The `text` action. **You** read a sample: no scan finds everything |
| Aggregate or top-code indirect identifiers, dates of birth | Group values: bins, top- and bottom-coding, month or year |
| Check combinations of variables (k-anonymity) | The Indirect identifiers tab; the package is not built below k |
| Aggregate or jitter household GPS | The GPS tab: DHS displacement or a grid cell |
| Document every step | The package README lists what was done to each column |
| Remove PII from code and logs | Scripts and both logs are redacted with the data |

Not covered, so check these yourself before sharing:

- **The questionnaire and the data dictionary's choice lists** are included
  as they are. Choice labels that name enumerators, villages or facilities
  stay in them.
- **Places with fewer than 20,000 people**: DataSure does not know
  population sizes. Group or mask small locations yourself.
- **Columns derived in Prepare Data** from an identifier are not followed:
  review them like any other column.
- **A final check**: do a second sweep of the package, and re-run your
  analysis on it, since grouping and displacement change results.

**De-identified is not anonymous.** k-anonymity protects against singling a
record out by the columns you chose, not against every inference, and a
displaced point still places a household within a few kilometres. Review
the data before you share it.

#### Change Log

All preparation steps are tracked:

- Action type
- Affected columns
- Timestamp
- Applied to which datasets

If your steps remove every row, the Prepare Data page warns you and keeps the
Change Log, so you can remove the step that caused it. Check pages show that
the dataset has no rows instead of running checks.

**Demo Example**:
Convert `submissiondate` column to datetime format for both survey and backcheck datasets:

1. Select the **demo_survey** dataset
2. Click "Add data prep step"
3. Select "Transform Column"
4. Choose "submissiondate" column
5. Select "string to datetime" function
6. Click "Add"
7. Repeat for **demo_backcheck** dataset

---

### Step 4: Configure Checks

**Purpose**: Set up data quality validation rules

**What You'll Do**:

- Create check configurations
- Map dataset columns to quality checks
- Connect survey and backcheck data
- Define validation parameters

#### Creating a Check Configuration

**Steps**:

1. Click "Add New Check Configuration" (+ button)
2. **Configuration Details**:
   - **Name**: Descriptive name (e.g., "Household HFCs"), following the same
     naming rules as dataset aliases
   - **Survey Dataset**: Select main survey dataset (e.g., "demo_survey")

3. **Configure Key Columns**:
   - **Key Column**: Unique row identifier
     - Must be unique for every row
     - If none exists, create during data preparation
     - Example: "KEY", "uuid"
   - **ID Column**: Survey respondent identifier
     - May have duplicates (multiple visits)
     - Example: "hhid", "respondent_id"
   - **Enumerator Column**: Data collector identifier
     - Example: "enum_name", "enumerator_id"
   - **Date Column**: Submission/collection date
     - Must be in date format
     - Example: "submissiondate", "starttime"

4. **Optional Columns**:
   - **Team Column**: Team or group assignment
   - **Form Version Column**: Survey version field
   - **Duration Column**: Interview length field
   - **Target Number of Responses**: Expected total submissions

5. **Optional: Add Backcheck Dataset**:
   - Select backcheck dataset
   - Must have matching ID column
   - Used for validation comparisons

6. **Optional: Add Tracking Dataset**:
   - A tracking file (one row per unit, such as a village, with its target)
     or a master list (one row per expected respondent)
   - Import it on the Import Data page like any other dataset
   - The Progress check takes its target from it; see
     [Target from a tracking dataset](#target-from-a-tracking-dataset)

7. Click "Add Check Configuration"

#### What Happens Next

DataSure automatically creates a comprehensive quality analysis page with:

- **Summary Report**: Overall data quality metrics
- **Survey Progress**: Submission trends and targets
- **Duplicates**: Duplicate record detection
- **Missing Data**: Missing value analysis
- **Outliers**: Statistical outlier identification
- **Enumerator Stats**: Performance metrics by enumerator
- **Descriptive Stats**: Distribution analysis
- **Back Checks**: Validation error rates
- **GPS Checks**: Location data quality

**Demo Configuration**:

- **Name**: "Household HFCs"
- **Survey Dataset**: "demo_survey"
- **Key Column**: "KEY"
- **ID Column**: "hhid"
- **Enumerator Column**: "enum_name"
- **Date Column**: "submissiondate"
- **Team Column**: "team_id"; **Duration Column**: "duration"
- **Target Number of Responses**: 200 (optional)
- **Backcheck Dataset**: "demo_backcheck", with Backcheck Date
  "submissiondate", Backchecker "bcer_name", Backchecker Team "team_id" and
  Target Percentage 10

#### Setting Up Project Overview

The **Summary Report** section, below the check configurations, sets up the
**Project Overview** page: a summary of the whole project for principal
investigators and donors. It says whether Project Overview is on and which
pages it includes. Click **Set Up Project Overview** (or **Edit Project
Overview** once it has been saved) to open the setup dialog, where you can:

- Turn on **Show Project Overview**.
- Give the project a title and a short description, which the page shows at
  the top.
- Choose the pages to include, with one toggle per check page. A new page
  starts left out.
- For each included page, choose up to three columns to **Break down by**,
  such as district or treatment arm. Identifier columns (the Survey KEY and
  ID, enumerator, team, backchecker and backchecker team columns) and the
  page's GPS columns, set up in GPS Checks or not, are never offered. Nor
  are columns that may be free text: those with more than 50 distinct
  values, and text columns where most answers were given by only one
  submission, such as names or comments. With few submissions, early in
  fieldwork, a real category column such as district can look like free
  text. A column you chose that the data withholds stays chosen, marked
  "(not shown now)", and appears on Project Overview once there are enough
  submissions.
- Set the **Suppression threshold** (5 by default): breakdown groups with
  fewer submissions than this are hidden. Raise it if an ethics board or
  data agreement asks for a stricter rule.

The dialog opens with what you saved last, so you can change any of it.
Click **Save** to save, or **Cancel** to close without saving. Project
Overview then appears at the
top of **DQA Reports** in the sidebar, as long as it is turned on and at
least one page is included. Removing a check page doesn't change which other
pages are included.

---

### Step 5: Review Reports

**Purpose**: Analyze data quality results and identify issues

**What You'll Do**:

- Open a check page from **DQA Reports** in the menu (one page per check
  configuration)
- Move between the quality checks on that page
- Review metrics and visualizations
- Identify data quality issues
- Export findings for action

#### Project Overview

**Project Overview** sums up the included check pages on one screen. It is
meant to be shown to principal investigators and donors, so it shows totals
only. It never shows individual records, respondent or enumerator IDs, GPS
points, free text, column names or reviewer names.

At the top, **Across all surveys** shows the project totals: interviews, the
percentage of the combined target, and the issues found, resolved and still
open. Below the totals, each included page has a card, at most three to a
row. Each card has a progress bar against the page's target, saying what it
counts: completed interviews, or unique IDs when no completion condition is
set on the Progress check. Below it, one line each shows:

- The latest submission date, without the year when it is this year
- Issues still open and issues resolved, each with its change over the
  comparison period in grey, such as "+2"
- The backcheck error rate, or "Not set up" when the page has no backchecks

The lines wrap on narrow screens rather than cutting values off.

The figures are the ones each page's Summary shows. Issues are the
duplicates, outliers and constraint violations, GPS outliers and backcheck
mismatches on the page's Summary rows. A check that isn't set up on a page
is left out of that page's figures, not counted as zero, and a page with no
data shows "No data loaded yet". If a check's numbers can't be computed, the
card names it and leaves it out.

Changes are measured over the comparison period chosen on Summary. A page
without a date column has no changes, and the totals then show none either.
The percentage of the combined target only appears when every included page
has data and a target, and all count progress the same way, so it never
mixes completed interviews with unique IDs.

**Review effort** shows the work that goes into data quality across the
included pages, each figure with its change over the comparison period:

- **Corrections logged**: entries in the correction logs, including values
  corrected or removed, rows removed and flags accepted
- **Backcheck attributions**: mismatches attributed to an error source
- **Reviewers**: how many people logged a correction or an attribution. It is
  a count only; names are never shown.
- **Days with review activity**: days on which at least one correction was
  logged

**Fieldwork activity** is a calendar of the included pages' fieldwork, one
square per day, with weeks across and days down. Weeks start on the day
chosen for the comparison period on Summary. It has two bands:

- **Interviews**: completed interviews by the day each ID was first
  completed, added up across pages (it needs a survey date on the Progress
  check). The squares add up to the Interviews total.
- **Corrections**: correction-log entries by the day they were logged.

Darker squares have more. A grey square had none, a near-white square is
after the last submission, and squares before the first submission are
blank. Hover over a square to see its date and count. The calendar runs from
the week of the first submission to the week of the last, or to a later
field end date. Each field end date set on the Progress check is a dashed
line, labelled with the date and the pages that end then, with that day
outlined. Beside the calendar are the fieldwork days (days with interviews,
of the days from the first submission to the last), interviews per
fieldwork day and the busiest day.

**Survey details** shows one page at a time. Pick a page with the buttons at
the top of the section; only that page's details are computed. It shows:

- Progress: achieved, target and percentage, saying what progress counts. A
  note explains when it counts unique IDs because no completion condition is
  set.
- A progress chart, when the Progress check has a survey date: completed
  interviews to date (orange) against a dotted target line. With a field end
  date, a dashed green **Schedule** line rises from 0 at the first
  submission to the target on the end date; the gap is shaded orange when
  behind and green when ahead, and a dotted **At current pace** line shows
  where the pace leads by the end date. Without a field end date, the pace
  line runs on to the day the target would be reached. The pace is the
  interviews per calendar day over the two weeks up to the last submission,
  and a caption says how far behind or ahead the page is and where the pace
  leads.
- **Issues resolved by check**: one bar per check that counts issues, split
  into resolved (green) and still open (orange), the check with the most
  still open at the top. Below it, a table lists each check set up on the
  page that counts issues, with issues still open, resolved and flagged
  (open plus resolved), and the change over the comparison period. The
  figures are the ones the page's Summary shows; a check whose numbers
  could not be computed is only in the table.
- **Backchecks**, when backchecks are set up: the error rate and its change,
  coverage against the backcheck target, backchecks done against the number
  expected, and mismatches attributed
- **Effort by action**: values corrected, flags accepted, values removed,
  rows removed and backcheck attributions
- **Breakdown**, when breakdown columns are chosen for the page: pick one
  column with **Break down by** to see a table of its 15 largest
  groups by submissions, with the rest folded into **Other** (or **Other
  (all remaining)** when one of the shown groups is itself called "Other").
  Blank answers form a **(no value)** group. Each group
  shows its submissions, its share of all submissions and its open issues.
  Open issues by group are the duplicates, outliers and constraint
  violations and GPS outliers found in the group's records; a record with a
  duplicated ID counts once. Missing Values is left out, and a caption says
  so. Issues on records no group shows, such as a record that is no longer
  in the survey, count only in **All submissions**, and the caption says
  how many there are.
- **Group targets**, when the page's progress target comes from a tracking
  file or master list and the breakdown column is one of its unit or parent
  columns: the table adds **Target** and **% of target** for each group.
  Targets are the ones the Progress page's **By unit** table shows: a
  tracking file's targets summed per unit or parent, or a master list's
  respondents counted. **% of target** counts completed IDs (unique IDs when
  no completion condition is set), as on the Progress page. A group the
  tracking dataset has no target for shows "—". Values that name the same
  unit, such as "01" and "1" when leading zeros are ignored, share one row
  (labelled "01 / 1"), so its target is shown once. If the column also has a
  value that is literally "01 / 1", the shared row is labelled "01 / 1 (same
  unit)" so both rows are shown. For any other column, or a
  page without a tracking dataset, the table shows submissions and share
  only, with a caption saying why. Group targets are never entered on
  Project Overview: change them in the tracking dataset or the Progress
  settings.

To protect respondent privacy, a group with fewer submissions than the
suppression threshold shows "<5" (for a threshold of 5) in every column,
its target included.
When exactly one group is hidden this way, the next smallest group shows
"hidden", so the first can't be worked out from the total. When the hidden
group has a target, the next smallest group with a target is hidden instead,
so its completed IDs can't be worked out either. A notice says
when values are hidden. The **All submissions** row at the bottom is never
hidden. Breakdowns appear only in Survey details, one column at a time,
never in the totals across all surveys.

A page with no survey data shows only "No data loaded yet".

#### Finding a Check

Each check page shows two rows of controls above the report:

1. **Group**: Overview, Data integrity, Field team or Exploration.
2. **Check**: the checks in the selected group.

| Group | Checks |
| --- | --- |
| Overview | Summary, Progress |
| Data integrity | Missing Values, Duplicates, Outliers & Constraints, GPS Checks |
| Field team | Enumerator Stats, Backchecks |
| Exploration | Descriptive Stats |

Every check is at most two clicks away. Choosing a group opens the check you
last used in that group, or its first check. Only the selected check runs, so
the page responds faster than when every check ran at once.

The page opens on the check you last viewed on it, or on **Summary** the first
time. The selected check is part of the page address, for example
`...?check=duplicates`, so you can bookmark or share a link to a check. A link
always opens the check it points to; a link to a check that does not exist
opens the last viewed check or Summary.

#### Remembered Filters

Each check remembers its filters, selections and sort order, such as
Summary's "Progress by" column and time period, the Progress time period and
extra attempted-interview columns, the Missing Values threshold, date,
grouping, comparison and correlation choices, the duplicates sort order, the
outlier table toggles and inspected column, the extra columns shown in the
duplicates and outliers reports, the GPS map colour and filter, detection
method, Auto-Clustering **Number of Neighbors** and **Expected Outlier
Proportion**, clustering column and distance threshold, the enumerator summary
information, periods, columns and statistics, the backcheck comparison filters,
productivity period and staff statistics view, and the Descriptive Stats
histogram and value counts choices. They stay set when you switch to another
check and back, and when you reopen the app.

- Pagination, search boxes and the inputs in dialogs always start fresh.
- A remembered value that no longer matches your data, for example an
  enumerator, column or dataset that was removed, is dropped quietly and the
  filter goes back to its default.
- **Reset filters**, beside each check's settings (or its title, on Missing
  Values and Descriptive Stats), clears that check's remembered filters only.
  Its settings and the other checks' filters stay.
- Remembered filters are personal. They are not included when you export a
  project configuration, apply one to a project, or build a replication
  package.

#### Check Status

A check that cannot show results yet is muted in the check row, with an icon
and a text marker:

- **not set up**: something you can configure is missing, for example
  Backchecks with no backcheck dataset or Outliers & Constraints with no
  columns added. Opening the check explains what is missing and shows its
  settings below the message ("Set it up below"). Backchecks instead says
  to fix it on the page linked below, and links to Configure Checks or
  Import Data, where its dataset is chosen and imported.
- **not applicable**: your data cannot support the check, for example GPS
  Checks when no column looks like GPS data, or Backchecks when the
  backcheck dataset has no rows. Opening the check explains why and still
  shows the check's settings, so you can, for example, add a GPS column
  configuration for columns with other names. GPS Checks is ready as soon as
  a saved GPS column configuration uses columns in the data.
- **error**: the check failed. It shows the error and an **Error details**
  section to include in a bug report. The other checks keep working.

Muted checks can still be opened.

*Detailed report information is provided in the [Quality Check Reports](#quality-check-reports) section below.*

---

### Step 6: Correct Data

**Purpose**: Fix identified data quality issues, or record that a flagged value
is correct

**What You'll Do**:

- Correct a flagged record from the check page that flagged it, or any record
  from the Correct Data page
- Accept outliers, constraint violations and GPS outliers that are correct
- Attribute back check mismatches to whoever caused them
- Review, filter and undo entries in the Correction Log

#### Where to Make Corrections

You can correct data from the check pages and from the Correct Data page. Both
write to the same Correction Log, one per dataset, so a change made in one
place shows up in the other and in every report that uses the dataset.

| Page | What you can do | Details |
| --- | --- | --- |
| Outliers: constraint violations and outlier inspection tables | modify value, remove value, accept | [Correcting or Accepting Flagged Values](#correcting-or-accepting-flagged-values) |
| GPS Checks: outliers table | modify coordinates, remove coordinates, remove observation, accept | [Correcting or Accepting GPS Outliers](#correcting-or-accepting-gps-outliers) |
| Duplicates: ID duplicate cards | Keep, Modify ID or Drop each record | [Resolving a card](#resolving-a-card) |
| Back Checks: Comparison Details | attribute a mismatch to the Enumerator, Backchecker or Respondent (the data is not changed) | [Attributing Mismatches](#attributing-mismatches) |
| Correct Data | modify value, remove value, remove row, for any KEY and column | [Correction Actions](#correction-actions) |

On the Outliers and GPS Checks pages, click **Review** on a flagged row to open
a correction form with the KEY and current value filled in: one column on
Outliers, the latitude and longitude pair on GPS Checks. You correct one record
at a time. After you save, the page reloads and shows a confirmation. A
correction applies to every row with the same KEY.

Duplicates and Back Checks work differently. Duplicate and unmatched IDs are
resolved on per-ID cards (see [Resolving a card](#resolving-a-card)), and back
check mismatches are attributed rather than corrected, one or several at a
time (see [Attributing Mismatches](#attributing-mismatches)).

The Correct Data page keeps working as before, for any record, including ones
no check flagged. It is also the only place to undo a correction or an
acceptance. It lists acceptances but can't create them, because it has no
check flag to accept.

#### Choosing a Check Page

The buttons at the top of the Correct Data page list your check pages, one per
check configuration. They wrap onto more lines on projects with many forms.
Only the selected check page's corrections load.

- The page opens on the check page you last reviewed, also after you reopen
  the app, so you can fix what you found straight away. Otherwise it opens
  on the check page you last chose here, or on the first one.
- The selected check page is part of the page address, for example
  `...?page=household_hfcs`. A link always opens the check page it points to.
- A check page with nothing to correct is muted and marked **not set up**: it
  has no survey KEY column configured, or its survey data has not been
  imported. Selecting it explains what is missing.
- The **Survey data** / **Backcheck data** choice and the Correction Log
  filters are remembered for each check page, also after you reopen the app.
  **Reset filters** clears them for the selected check page.

#### Accept as Valid

**accept** records that a flagged value was reviewed and is correct, without
changing the data. It is offered for outliers, constraint violations and GPS
outliers only:

- A reason is required.
- An acceptance covers one check, one KEY and one column: accepting an outlier
  does not accept a constraint violation on the same value. A GPS acceptance
  covers the KEY's latitude and longitude together.
- Accepted flags are hidden from the tables and left out of the metrics. Turn
  on **Show reviewed** to see them again, highlighted in green.
- An acceptance lapses, and the value is flagged again, if the value changes
  (for GPS, if either coordinate changes).
- Accepting a **hard** constraint violation needs an extra confirmation, and
  the entry is highlighted in red in the Correction Log.

Duplicates and back checks can't be accepted. An ID belongs to one record, so
a duplicate ID is resolved on its card or left out with **Records to
Include**. Back check results measure data collection quality, so a mismatch
is attributed instead.

#### Back Check Mismatches

The Back Checks page never changes survey or back check data. Instead, click
**Review** on a mismatch in Comparison Details and attribute it to the
**Enumerator**, the **Backchecker** or the **Respondent**. To attribute several
mismatches at once, select their rows first. Attribution leaves the mismatch
counts and the regular error rate unchanged. The statistics show an **adjusted
error rate** next to the error rate. There are two: the enumerator adjusted
rate leaves out mismatches attributed to the back checker or the respondent,
and the back checker adjusted rate leaves out those attributed to the
enumerator or the respondent. Attributions are kept in their own
attribution log, not in the Correction Log. See
[Attributing Mismatches](#attributing-mismatches).

#### Duplicate and Unmatched IDs

All ID problems are resolved in the Duplicates check, where each duplicate ID
has a card that compares its records side by side. A **Survey data** /
**Backcheck data** switcher adds cards for duplicate back check IDs and for
back checks whose ID is not in the survey data. Choose **Keep**, **Modify ID**
or **Drop** for each record, then save the card once with one reason. Either
every correction on the card is saved or none are. Save is allowed only when
at most one included record keeps the ID. See
[Resolving a card](#resolving-a-card).

A repeat visit that legitimately shares an ID, such as a failed first attempt
followed by a completed interview, is handled with the **Records to Include**
filter in the [Duplicates Settings](#duplicates-settings) instead. The Back
Checks comparison uses the same filters, and leaves out unresolved duplicate
IDs until they are resolved in the Duplicates check.

#### Correction Actions

These actions are on the Correct Data page.

##### Modify Value

Change specific field values:

**Use Cases**:

- Fix typos in IDs
- Correct miscoded responses
- Update incorrect dates

**Steps**:

1. Click "Add correction step" (+ button)
2. **Select Key**: Choose record to modify
3. **Select Action**: "modify value"
4. **Select Column**: Choose field to modify
5. **Current Value**: Auto-populated
6. **New Value**: Enter correct value
7. **Reason**: Document why (required)
8. Click "Apply"

##### Remove Value

Replace specific value with null/missing:

**Use Cases**:

- Invalid responses
- Data entry errors
- Out-of-range values

**Steps**:

1. Click "Add correction step" (+ button)
2. **Select Key**: Choose record
3. **Select Action**: "remove value"
4. **Select Column**: Choose field
5. **Reason**: Document why (required)
6. Click "Apply"

##### Remove Row

Delete entire survey records:

**Use Cases**:

- Test submissions
- Duplicate surveys (after investigation; the Duplicates check cards are
  quicker, see [ID Duplicates](#id-duplicates))
- Invalid records

**Steps**:

1. Click "Add correction step" (+ button)
2. **Select Key**: Choose record to remove
3. **Select Action**: "remove row"
4. **Reason**: Document why (required)
5. Click "Apply"

#### Correction Audit Trail

All corrections are tracked with:

- Record identifier (key)
- Column modified
- Original value
- New value
- Action type
- Reason for correction
- Timestamp
- Status of the last reapply, with the reason if it failed
- Source: the page that made the entry: `corrections_page` (the Correct Data
  page), `outliers`, `constraints`, `duplicates` or `gps`
- User: who made the entry. This is your computer login unless you set a
  **Reviewer name** in the sidebar, which DataSure remembers across sessions.
  Entries logged before DataSure recorded the user show an empty User.

The replication package includes the full log as
`4_output/3_logs/correction_log.csv`, User column included. Before sharing a
package outside your team, check **Exclude reviewer names** on the Export
Replication Package page, then build the package. The User column is kept
but left blank in the exported copy. The project's own Correction Log is not
changed. The option is off by default.

The log can also contain **accept** entries. An accept entry records that a
flagged value was reviewed and is correct. It never changes the data, and the
Check type column shows which check it applies to. It stays in effect only
while the value is unchanged; once the value changes, its Status shows
`Inactive` with the reason. Accept entries are kept in `correction_log.csv`
in the replication package but are not part of the corrections script. You can
remove an accept entry with "Remove correction step" like any other entry.
Accepting a hard constraint violation sets Severity to `hard`, and those rows
are highlighted in red.

To blank a cell, use "remove value": "modify value" needs a non-empty new
value (`0` is valid).

If corrections or prep steps remove every row, the page warns you. The
Correction Log and "Remove correction step" stay available, so you can remove
the entry that caused it. There are no records left to add corrections to.

##### Filtering the Log

Above the Correction Log, **Source** and **Action** filters list the sources
and actions that appear in the log. Select one or more values to show only
the matching entries; with nothing selected, a filter shows everything. The
two filters combine, so selecting the `gps` source and the `accept` action
shows only GPS acceptances. While a filter is on, a caption counts the entries
shown out of the total; if nothing matches, a message says so instead. The
filters only change what the table shows: "Remove correction step"
still lists every entry.

#### Correcting Back Check Data

On a page with back check data, a **Survey data** / **Backcheck data**
switcher under the check page name picks the dataset. The back check data
has its own Correction Log, removal list and preview. Back check results
measure data quality, so on back check data you can only modify the ID (the
Survey ID column set in the Backchecks settings) or remove a row. Back
check data that was never prepared is corrected from its imported data. The
Duplicates check has the same switcher, and its back check cards write to the
back check data's Correction Log.

#### Verifying Corrections

Reports read the corrected data every time they load, so there is nothing to
refresh:

1. After saving on a check page, the page reloads with the correction applied.
   After saving on the Correct Data page, open the report again.
2. Check that the flag is gone. On the Outliers page, turn on **Show
   reviewed** to see corrected values marked Corrected.
3. In the Correction Log, check that the entry's Status is `Successful`. If
   new data or a prep change means a correction can no longer be applied, its
   Status shows why. This includes a correction of a blank value that was later
   filled in at source: the source value is kept and the correction fails.

**Demo Example**:
Correcting duplicate household ID:

**Issue**: Two records with same hhid "UP015-005"
**Investigation**: One record has typo, should be "UP015-055"

**Steps**:

1. Open the Duplicates check and find the card for "UP015-005"
2. On the record with KEY "uuid:0dk0vt97-786b-250u-34k7-z34615zz820c",
   choose **Modify ID** and enter "UP015-055"
3. Leave the other record on **Keep**
4. **Reason**: "Wrong ID entered"; **Note**: "Typo confirmed with the field
   team"
5. Click **Save**. The card disappears and **Resolved** goes up by one.

The same correction can be made on the Correct Data page with "modify value"
on the "hhid" column.

---

### Step 7: Replication Package

**Purpose**: Export everything needed to reproduce your corrected dataset

On the **Export Replication Package** page, select a check page under **Page
Name**, review **Selected page details** and **What's inside the zip?**, then
click **Build Replication Package**, then
**Download replication package (.zip)**. See
[Correction Audit Trail](#correction-audit-trail) for the **Exclude reviewer
names** option.

#### Personal information

The package is **de-identified** unless you tick **Include personal data
(PII)**. Each column gets the action chosen in
[PII Review](#pii-review), and a flagged column with no action is masked.
The actions are applied to the raw, prepared and corrected data, the
correction log and the preparation log before anything else is built, so no
data file, codebook or script in the package holds a redacted value. On a
redacted column's corrections, the reason is replaced with `[REDACTED]`,
because it can quote the value; corrections on a dropped column are left
out. The
file name ends `_deidentified`, and the README lists what was done to each
column. The scripts run on the de-identified raw data; a preparation step
that reads a redacted column is listed in a warning after the build, because
it may not give the same result.

The package is not built while records are too few alike on the
quasi-identifiers you chose (see
[Indirect identifiers](#indirect-identifiers)); corrections on a grouped or
blanked column are left out.

With **Include personal data (PII)** ticked the data goes out as it is,
`4_output/3_logs/pii_decisions.csv` lists each column's action, and you must
confirm you are downloading to an encrypted, access-controlled location.

#### Data dictionary

For a dataset with a dictionary (any mode but None, see
[Data Dictionaries](#data-dictionaries)), the package's codebook is
`1_docs/2_codebooks/{survey}_dictionary.xlsx`, a data dictionary to share
with PIs, with your template's values applied. It replaces `codebook.csv`,
which datasets without a dictionary still get. It has four sheets:

- **Instructions**: what each sheet holds and what each Variables column means
- **Variables**: one row per raw column, with its question label, type,
  relevance, calculation, choice list, missing rate and PII status, then its
  Stata name and missing rate and distinct values in the final data (after
  Prepare Data and corrections). Columns added in Prepare Data come last,
  without form details. Unlike `codebook.csv`, it shows no sample values
- **Choices**: each choice list's codes and labels. A list is named after its
  question, because SurveyCTO's compiled form doesn't keep XLSForm list names
- **Summary stats**: counted only over the rows where the question was asked

DataSure builds the dictionary from the form definition it stores when it
loads the data. A dataset loaded before version 1.3 has none, so the package
is built without the dictionary and the page shows a note. To add it, turn
**Refresh** on for the dataset on the Import page, click **Load data**, then
build the package again. Server datasets have no dictionary, and local files
have one only with a template.

#### data-dict.yaml (optional)

Check **Include data-dict.yaml** under **Page Name** to add
`1_docs/2_codebooks/data-dict.yaml`, a machine-readable data dictionary in the
[data-dict.yaml format](https://data-dict.tidyverse.org/) for Python, R and
automated pipelines. It is off by default; unchecked, the package has no YAML
file and the README doesn't mention one.

The file describes `3_data/3_final/{survey}_corrected.parquet`, by its column
names, and is built from the same dictionary as `{survey}_dictionary.xlsx`,
template edits included:

- each column's label, and for a select_one question its choice codes and
  labels (from the choice list, not the data)
- personal information (`pii: yes`) marked `display: restricted`
- the key column marked `primary_key`
- the lowest and highest value (`range`) of numeric and date columns that are
  not personal information: the only values it takes from the data

It has no sample values. The format needs sample values to state a text or
plain number column's type, so for those columns the type is written in the
column's description instead. For a dataset without a dictionary (mode None)
the file lists each column with its type only.

#### Stata variable names

DataSure accepts any column name, but Stata accepts a name only if it:

- has at most 32 characters
- starts with a letter or `_`
- uses only plain letters, digits and `_`
- isn't a name Stata reserves, such as `in`, `byte` or `str80`

When the package uses a name that breaks these rules, whether it came from
your imported data or from a Prepare Data step, the page lists it under
**Stata variable names** with the name the package will use instead. The
proposed name:

- replaces spaces and punctuation with `_`, and accented letters with plain
  ones (`visit date` becomes `visit_date`, `âge` becomes `age`)
- puts `_` before a leading digit (`2nd_visit` becomes `_2nd_visit`)
- puts `_` after a reserved name (`in` becomes `in_`)
- is cut to 32 characters
- gets `_2`, `_3` and so on if another column, or a variable the package's
  scripts create such as `_ds_row`, already has the name

Names Stata accepts never change. To choose your own name, edit it in the
table. DataSure checks it against the same rules and against the other
columns, and saves it with the project for later builds. If an edited name
can't be used, **Build Replication Package** stays disabled until you fix it.
If a saved name stops working, for example because a re-import added a column
with that name, the page tells you and uses the proposed name instead. Saved
names aren't included when you export the project configuration.

In the package, `import_data.do` renames these columns right after import, and
`prepare_data.do`, `corrections.do` and the codebook use the Stata names. A
column a Prepare Data step creates gets its Stata name in that step. Each
renamed variable is labelled with its DataSure name.

---

## Quality Check Reports

### Summary Report

**Purpose**: High-level overview of data quality

#### Sections

##### Summary Settings

Configure global parameters:

- **Survey Date**: Submission date column
- **Total Expected Interviews**: Target sample size

##### Data Summary

Quick dataset overview:

- String columns count
- Numeric columns count
- Date columns count
- Total rows

##### Submission Details

Submission patterns:

- Today's submissions
- This week's submissions
- This month's submissions
- Total submissions
- **Submission Trend Chart**: Line chart showing submissions over time

##### Progress

Collection progress metrics:

- **Progress Bar**: Percentage of target achieved
- Average submissions per day
- Average submissions per week
- Average submissions per month

**Progress by Subgroups**:

- Select categorical column (state, region, enumerator)
- View progress by category
- Toggle time intervals (Auto, Daily, Weekly, Monthly)

##### Check Health

After Progress, Summary lists every other check in one row each, so you can see
where to start triage. The rows are grouped like the check navigation
(**Overview**, **Data integrity**, **Field team** and **Exploration**) under
one shared column header, and each check sits in its own box. Each row shows:

- **Check**: the check's name
- **Status**: a coloured pill with an icon and a label, so the status does not
  rely on colour alone
- **Outstanding**: the issues still to deal with, with a detail line under the
  number. For a check that is not ready, the reason instead
- **Resolved**: the issues already resolved through corrections, acceptances
  or error-source attributions, or "—" for checks that resolve nothing or
  when the count can't be worked out
- **Open →** or **Set up →**

| Status | Colour | When |
| --- | --- | --- |
| **Not set up** | Grey | The check needs settings first |
| **Not applicable** | Grey | The check has nothing to work with on this page, for example GPS Checks without a GPS column |
| **Error** | Red | The check failed, or its numbers could not be worked out, for example because its saved settings no longer fit the data. The detail line says why; the other rows still show |
| **Flagged** | Amber | The check is ready and has more than 0 outstanding issues |
| **No issues** | Green | The check is ready and has 0 outstanding issues. Progress, Enumerator Stats and Descriptive Stats only describe the data, so they are green when ready |
| **Ready** | Blue | The check is ready, but Summary does not count its issues, so it makes no claim about them. Open the check to see them. GPS Checks shows this until outliers can be detected (fewer than 6 points for Auto-Clustering, or no clustering column chosen for Cluster by Column), as does Backchecks when no values were compared |

| Check | Outstanding | Detail | Resolved |
| --- | --- | --- | --- |
| Progress | Completed IDs out of the target, for example "310 / 500", or the completed IDs when no target is set. With a tracking dataset the target is its total | Share of the target reached | — |
| Missing Values | Share of columns where every value is missing, counting missing codes | "of columns all missing (5 of 40)" | — |
| Duplicates | Duplicate survey IDs not yet resolved, after Records to Include | "duplicate IDs" | Duplicate IDs resolved through corrections |
| Outliers & Constraints | Outliers plus constraint violations, leaving out accepted flags | For example "3 outliers (1.4% of values), 1 constraint violation" | Flags accepted as valid, and corrected values that were flagged before the correction and are no longer flagged, once for each check that flagged them. Correcting a value that was never flagged does not count |
| GPS Checks | The check's **Outliers Detected**: GPS outliers not yet accepted, for the GPS configuration, detection method and settings last chosen in the outliers section | For example "GPS outliers (4.00% of 250 points)" | Points accepted as valid, and points whose coordinates were corrected or that were removed from the GPS outliers table and are not outliers now. Each point counts once |
| Enumerator Stats | Enumerators active in the past 7 days, out of all enumerators | "active in the past 7 days" | — |
| Backchecks | Mismatches with no error source attributed | The total error rate, for example "4.25% error rate" | Mismatches attributed to the enumerator, backchecker or respondent |
| Descriptive Stats | Status only | — | — |

Backchecks counts unattributed mismatches rather than the error rate because
the error rate is above 0 on nearly every project and would keep the row amber.
Review each mismatch on the Backchecks tab and attribute it to an error source
to move it from Outstanding to Resolved.

A GPS point whose coordinates were corrected but that the check still flags as
an outlier stays in **Outstanding**, not **Resolved**: the correction did not
fix it. Accept it as valid, or correct it again, to resolve it. Only corrected
points that are no longer outliers count as resolved.

Each number is the number the check itself shows. The numbers are worked out
again only when the data, the check's settings or its corrections change, so
Summary stays quick. For GPS Checks, changing the GPS configuration, detection
method, clustering column or Auto-Clustering sliders in the outliers section
also counts again; other GPS view choices, such as the map colour, do not. The
GPS count needs no Mapbox token.

###### Comparison period

The collapsible **Comparison period** box above the rows sets what the
**Change** column compares with. "Today" is your computer's date.

| Option | Compares with |
| --- | --- |
| **Day** (default) | The end of yesterday |
| **7 days** | The end of the day 7 days ago |
| **Week** | The start of this week. Choose the first day of the week under **Week starts on** (default Sunday) |
| **30 days** | The end of the day 30 days ago |
| **Month** | The start of this month (the 1st) |

The choice is one setting for the whole project: it applies to Summary on
every check page and is remembered next time. It is personal, so project
exports leave it out.

Each check is worked out again on the submissions dated on or before the start
of the period, and compared with now. Submissions without a date never count
as new.

| Check | Change shows |
| --- | --- |
| Progress | IDs first completed in the period, for example "▲ 12 new completions since yesterday". An ID completed before the period does not count again when it is submitted again |
| Missing Values | The change in the share of columns all missing, in percentage points, for example "▼ 2.50 pp since yesterday" |
| Duplicates | Unresolved duplicate IDs held by a submission dated in the period, for example "▲ 3 new since yesterday". An ID that was already duplicated before the period counts when a submission in the period joins it |
| Outliers & Constraints | Flags on submissions dated in the period that are not accepted or corrected. The flags are not worked out again on the earlier submissions, since that would move the outlier bounds |
| GPS Checks | GPS outliers on submissions dated in the period that are not accepted, for example "▲ 2 new since yesterday". Outliers are not detected again on the earlier submissions, since that would change which points stand out |
| Enumerator Stats | The change in enumerators active in the past 7 days, for example "▲ 2 more active since yesterday" |
| Backchecks | Unattributed mismatches on backchecks dated in the period |

Under **Resolved**, "+N since …" counts the resolutions made in the period
that are still in effect: corrections and acceptances from the correction log
(Duplicates, Outliers & Constraints, GPS Checks) and error-source attributions
(Backchecks). A duplicate ID counts when it was still duplicated at the start
of the period and a correction made in the period removed one of its records,
or changed or removed its ID; correcting another column of a record with that
ID does not count, and neither does a later correction to an ID that was
already resolved. The other checks follow the same rule: a flag, GPS point or
mismatch counts only if it was not yet resolved at the start of the period. A
flag that was accepted or corrected before the period and corrected again in
it does not count, and nor does a GPS point first accepted or corrected
before the period, or a mismatch attributed before the period and
re-attributed in it. An undone correction, an acceptance whose value has changed since,
and an attribution later changed back to Unattributed drop out.

If a row's change cannot be worked out, **Change** shows an error marker and
the reason instead of a number, and the row keeps its other numbers. Open the
check to see what is wrong.

The rows use Summary's date column: the date set in Summary's settings, else the
page's survey date. The Backchecks row uses the backcheck date column from its
settings. A caption under the box shows the latest submission date, so a
change of zero is explained. A row without a date column shows "—" in
**Change**. When no row has a date column, the box and the **Change** column
are hidden and Summary says "Set a date column in Summary settings to see
changes over time."; the Resolved totals still show.

Changes are worked out once per comparison period and kept with the other
numbers, so switching back to a period you have already viewed is instant.

Click **Open →** on a row to go to that check, or **Set up →** to open a check
that is not set up and configure it. Both update the page address, like
choosing the check in the navigation. Checks that do not apply to your data
have no button; their row says why.

---

### Progress Report

**Purpose**: Track completed interviews against the target, and see whether
fieldwork will finish on time

#### Counts

Progress counts three things:

- **Submissions**: every submission
- **Unique**: distinct survey IDs
- **Completed**: distinct survey IDs with at least one submission that meets
  the completion condition. With no completion condition, Completed equals
  Unique

The percentage complete, the progress bar and the Progress row on Summary use
Completed out of the target, so duplicate submissions, refusals and partial
interviews don't overstate progress.

#### Header

The header sits at the top of the page, above the sections. It shows:

- any problems with the tracking dataset (see
  [Target from a tracking dataset](#target-from-a-tracking-dataset))
- where the target comes from (a fixed number, a tracking file or a master
  list, with the dataset's name) and the completion condition the numbers
  are based on
- a **things need attention** pill when Overview has to-do cards. Select it
  to jump to them
- the percentage complete and the completed IDs out of the target, with how
  many are still to go, above a progress bar. Past the target the bar stays
  full and the percentage goes above 100%
- a status box that says in a sentence whether fieldwork will finish on
  time. The projected finish is when the target is reached at the current
  pace, counting today as a day of fieldwork, as **Days left** does:
  - **On track** (green): the projected finish and how many days before the
    field end date it falls
  - **Behind schedule** (amber): how many days after the field end date the
    projected finish falls, and the completions a day needed to finish on
    time
  - With no field end date, the projected finish alone
  - It also tells you when the target is reached, when the field end date
    has passed, when there are fewer than 3 days of submissions to work out
    a pace, and when nothing was completed in the last 7 days
- a row of smaller numbers:
  - **Submissions** and **Unique**, and **Completed** when no target is set
  - **Today**, **This week** or **This month**: IDs first completed in the
    current period against the per-period target, following the period
    chosen on Overview. Shown only when a per-period target is set
  - **Pace**: the mean completions per day over the 7 days up to the last
    submission (or since the first submission, when fieldwork lasted less
    than 7 days). A pause in submissions doesn't lower the pace. Shown as
    "—" with fewer than 3 days of submissions
  - **Days left**: days to the field end date, counting today. Shown only
    when a field end date is set

#### Overview

To-do cards come first, each shown only when its count is above zero and
linking to the section with the detail:

- **Unexpected IDs**: survey IDs not on the master list (Respondents)
- **Units below 50% of target** (By unit)
- **Untracked units**: survey units the tracking file has no target for
  (By unit)
- **Respondents open after 3+ attempts** (Follow-up)

Then a chart of completions against the target, with a **Daily**,
**Weekly** or **Monthly** choice:

- **Cumulative** (the default): completed IDs over time against the target
  path. With a field end date the target path rises from 0 to the target on
  that date; without one, or when the field end date is before the first
  completion, it is a flat line at the target
- **Per period**: completions in each period against the per-period target.
  Green bars meet the target, red bars fall short

Each ID counts once, in the period of its first submission that meets the
completion condition. The chart runs from the first completion to the
period of the last submission, so periods after data collection stopped are
not shown; periods in between with no completions show 0. A submission
dated after today, for example from a device with a wrong clock, counts as
Completed but is left out of the chart, the current period and the pace, so
the chart never runs past today. When the last
period is the current one it is drawn as unfinished: a dotted line or a
faded bar.

The chart view and period are remembered for the page.

#### Follow-up

Who needs another visit, and how many tries a completion takes. An attempt
is a submission of an ID; an ID's attempts are numbered from 1 in date order.

- **Need follow-up**: IDs attempted but never completed
- **Done on 1st try**: completions at the first attempt, as a share of all
  completions
- **Avg attempts per completion**: the mean attempt number completions came at.
  Submissions after an ID's first completion are not counted
- **3+ attempts, still open**: IDs still open after 3 or more attempts. When
  there are any, Overview shows a **Respondents open after 3+ attempts** card
  with a link down to this section
- **Attempts to outcome**: a chart that shows, for attempts 1, 2, 3 and 4+, how
  many IDs were completed at that attempt and how many are still open after
  exactly that many attempts (4 or more for 4+), so each open ID is in one bar
- **Follow-up queue**: one row per open ID, with its number of attempts and
  the outcome, date, days since and enumerator of its last attempt. The IDs
  with the most attempts come first, then those waiting longest since their
  last attempt. Filter it by last outcome and minimum attempts, and download
  it as CSV with the filters applied. Select a row to see each of its
  attempts: number, date, outcome and enumerator

The last outcome is the value of the outcome column in the completion
condition. Without an outcome column it shows "not complete". The enumerator
is the page's enumerator column.

The section's title shows how many IDs are in the queue when there are any.

Without a completion condition there is no queue. The section shows repeat IDs
(IDs submitted more than once), the submissions per ID and the most
submissions of one ID, with a chart of how many IDs were submitted 1, 2, 3 or
4+ times, and a note that setting a completion condition turns on the queue.

Follow-up needs the survey ID column. Without it the section asks you to
choose one, and shows no queue, badge or to-do card.

The queue filters are remembered for the page.

#### Target from a tracking dataset

The target is a fixed number unless the page configuration sets a
**Tracking Dataset**. The settings then decide how it is read:

| Tracking dataset | Target column chosen | Target |
| --- | --- | --- |
| none | — | Fixed number |
| set | yes | **Tracking file**: one row per unit with its target |
| set | no | **Master list**: one row per expected respondent |

- **Tracking file**: each unit's target is its target column. Submissions
  get their unit from the survey's unit column.
- **Master list**: each unit's target is its number of respondents.
  Submissions get their unit by matching their survey ID to the master
  list's ID column, so the survey needs no unit column. The master list's
  unit column is optional: without one, the first parent column is the
  unit, and without either, everyone is in a single **All** unit.
- **Parent columns** (optional, finest first, such as district then region)
  add levels to By unit. A parent's target is the sum of its units'.
- The total target is the sum of the units' targets. **Total Expected
  Interviews** then shows that total and can't be edited.
- **Completed**, **Remaining** and **% complete** count only completions in
  units with a target, as do the chart and the pace. Completions in
  untracked units, or by survey IDs not on the master list, have no share
  of the target, so they are left out and the header says how many there
  are. They are still in **Submissions** and **Unique**, and in the
  Untracked group on By unit.

IDs and units are matched as text with spaces trimmed, so `R-0012 ` matches
`R-0012`. Case matters. **Ignore leading zeros in IDs and units** also matches
`0123` to `123`.

The page tells you about any problem with the tracking dataset:

- A unit (tracking file) or ID (master list) that appears more than once
  stops the dataset being used, and the repeated values are listed. Fix the
  dataset and import it again.
- A row with no unit or ID is left out, and the page says how many.
- A missing, non-numeric or negative target counts as 0, and the page lists
  those units. A fractional target is rounded down, with its own warning.
- A master-list respondent with no unit is counted in a "(blank)" unit, with
  a warning. A unit whose rows disagree on a parent column is placed under
  the first value, and the page lists those units.

A tracking dataset that is set but not imported, or has no rows, leaves the
fixed target in use until it is imported. If a re-imported tracking
dataset, or a prep step on the survey, removes or renames a column chosen in
Target source, the page warns you and counts without it until you pick the
column again; Summary's Progress row won't match until you do.

#### By unit

Shown with a tracking file or a master list. A table of each unit's target,
submissions, unique and completed IDs, % complete and remaining
completions, with the lowest % complete first and the Untracked group last:

- **Level**: units, or a parent level, when parent columns are set
- **Show**: all units, those **behind** (below 50% of target), those **over
  target** (above 100%, tagged "Over target"), or the **Untracked** group
- **% complete** is a bar that fills at 100% and is red below 50%
- **Untracked** counts submissions whose unit isn't in the tracking
  dataset or has a target of 0, and survey IDs not on the master list
- Download the table as CSV, with the filter applied

The level and filter are remembered for the page.

#### Respondents

Shown with a master list. Each respondent on the list has a status:

- **Completed**: has a submission that meets the completion condition
- **Attempted not completed**: has submissions, none that meet it
- **Pending**: has no submissions

A survey ID not on the master list is **Unexpected**. Unexpected IDs have
no unit and are counted in the Untracked group.

- **To visit**: one table of the Pending and Attempted-not-completed
  respondents, grouped by unit with the unit furthest behind first, and
  each unit's % complete. Download it as a CSV
- **Unexpected IDs**: with their number of submissions and last submission
  date
- **Completed**: the respondents who completed

Choose **Extra columns for respondent lists** in the settings to show and
export master-list columns, such as a landmark, with each list.

Master lists often hold names and phone numbers. Treat them as
confidential, and check your organization's data rules before choosing them
as extra columns or sharing the exported lists.

#### Settings

The **settings** expander at the top of the page, as on Summary, holds every
Progress setting. Each is saved for the page as you change it:

- **Survey Key**, **Survey ID** and **Survey Date** columns
- **Target source**: with a tracking dataset, the target column, the unit
  column in the tracking dataset, the unit column in the survey (tracking
  file) or the ID column in the master list, the parent columns, the
  leading-zero toggle and the extra columns for respondent lists. To clear
  the target column or either unit column, choose **None**: a master list
  has no target column, and its unit column is optional. Without
  one, a note that adding a tracking dataset turns on By unit (and
  Respondents for a master list)
- **Total Expected Interviews**: the target number of completed IDs. It
  starts from the page's survey target. With a tracking dataset it shows the
  dataset's total and can't be edited
- **Target Completions Per Period**: completions per day, week or month; 0
  sets no target
- **Field End Date** (optional): the day fieldwork should finish
- **Completion condition** (optional): a consent column and the values that
  mean consent, and an outcome column and the values that mean a completed
  interview (for example `consent` = "yes" and `completion_status` =
  "complete"). A submission meets the condition when it has one of the
  values in each column set. Text, category, whole-number and true/false
  columns are offered, including decimal columns whose values are all whole
  numbers (as Stata's `gen` stores 0/1 codes). Date columns and columns with
  fractions are not. If refreshed data changes a column's type, saved values
  are converted to it (1 becomes "1" for a text column); values that can't
  be converted are dropped and the page warns you. When you change a column,
  values the new column doesn't have are dropped, so Summary's Progress row
  counts the same condition as the page. Values you chose stay chosen when
  refreshed data no longer has them. If a prep step removes or renames a
  column the condition uses, or it starts holding fractions, the page warns
  you and counts without it until you pick another column

---

### Duplicates Report

**Purpose**: Find survey and back check records that share an ID, and back
checks whose ID is not in the survey data

#### Sections

##### Duplicates Settings

Configure detection:

- **Survey ID**: Main identifier to check
- **Survey Key**: Unique key column
- **Date**: Submission date
- **Enumerator ID**: Data collector identifier
- **Records to Include**: Check only the records that match a condition, for
  example `consent == Yes`. Use it to leave out a failed first visit when the
  enumerator interviewed the respondent again under the same ID. Pages with
  back check data have a separate **Backcheck Records to Include** filter.
  Each page keeps its own filters. A filter that matches no records shows a
  warning and checks no records.

##### ID Duplicates

A **Survey data** / **Backcheck data** switcher picks the dataset. Each option
shows its number of unresolved duplicate IDs, for example **Survey data (3)**.
On pages without back checks, the option reads **Backcheck data (N/A)** and
cannot be selected. The back check view uses the Survey ID and Survey Key set
in the Backchecks settings.

Metrics above the cards:

- **Duplicate IDs**: IDs shared by two or more records
- **Records involved**: Records that share an ID
- **Missing IDs**: Records with no ID
- **Unmatched IDs** (back check view): Back checks whose ID is not in the
  survey data
- **Resolved**: Duplicate IDs that corrections have resolved, made on the
  cards or on the Correct Data page

Each duplicate ID has a card showing its record count and date range. The card
compares the records side by side, one column per record, and highlights the
fields that differ. By default it shows the KEY, date, enumerator (back checker
in the back check view) and team, plus the columns chosen in **Show more
columns in report**. Turn on **Compare all fields** to see every column, and
**Only differing fields** to hide fields that are the same in every record.

In the back check view, each unmatched back check has its own card with its
KEY, ID, date and back checker.

Search by ID or KEY, sort by group size or latest date, and move between pages
of 10 cards. **Download duplicates (CSV)** exports every record on the cards
that match the search, across all pages, with the displayed columns.

##### Resolving a card

An ID belongs to one record, so a duplicate ID can't be accepted as valid. A
repeat visit that legitimately shares an ID, such as a failed first attempt
followed by a completed interview, is handled with **Records to Include**
instead.

Each card lists its records with a choice of **Keep**, **Modify ID** or
**Drop**. **Modify ID** asks for the new ID. Choose a **Reason** and enter a
**Note**, then click **Save**. Save stays disabled, with a message saying
what's missing, until:

- at most one record keeps the ID;
- every new ID is filled in, differs from the current ID and from the other
  new IDs, fits the ID column (a number for a numeric ID), and is not already
  held by an included record (the message names that record's KEY); and
- a reason and a note are given.

Dropping every record removes the ID from the data, so it asks for a
confirmation first. An unmatched back check card offers **Modify ID** or
**Drop**; its new ID must be an ID in the survey data.

One save logs one correction per changed record, with the reason and note on
each, in the survey or back check data's Correction Log, with source
`duplicates`. Either every correction is saved or none are. The card then
disappears. A caption above the cards counts the corrections logged in this
session and links to the Correction Log, which is where you undo one: remove
it there, and the card comes back if the ID is duplicated again. A record with
no KEY, or whose KEY is also on another record (even one Records to Include
hides), can't be corrected on a card, because a correction applies to every
row with its KEY.

##### Other Duplicates

Shown in the survey view only. Check duplicates in non-ID columns:

- Phone numbers
- Addresses
- ID numbers
- Other identifiers

---

### Missing Values Report

**Purpose**: Analyze missing value patterns

#### Sections

##### Missing Data Settings

Configure missing codes:

- **Missing Labels**: Category names (Don't Know, Refused, N/A)
- **Missing Codes**: Numeric codes (-99, -88, -77)
  - Multiple codes separated by commas
  - Decimal codes such as `.999` are supported for surveys that used them.
    They only match columns that hold decimals, so `.999` never marks a `0`
    as missing in a whole-number column

Numeric codes count as missing, not as values, on the other checks: Outliers &
Constraints don't flag them, and Descriptive Stats and the enumerator
statistics leave them out of the mean, minimum and other statistics. Back
checks use their own settings for values to exclude.

##### Missing Data Statistics

Overview metrics:

- % overall missing values
- % columns with missing values
- % columns with at least one missing
- % columns with no missing values

##### Missingness by Column

Detailed column-level analysis:

- Column name
- Total missing count and %
- Null values count and %
- Don't Know count and %
- Refused to Answer count and %
- Not Applicable count and %
- **Sortable table**: Sort by any column
- **Filter slider**: Show columns with minimum % missing

##### Compare Missing Data Within Groups

Group-level comparison:

- Select grouping column (enumerator, region, state)
- Select columns to compare
- Table showing % missing by group

##### Missingness Over Time

Temporal patterns:

- Select date column
- Line chart showing % missing over time
- Identify data quality trends during collection

##### Nullity Correlation

Missing data relationships:

- Select columns to analyze
- Heatmap showing correlation of missingness
- Identify systematic missing patterns

##### Nullity Matrix

Visual representation:

- Matrix of all records and columns
- Red blocks: missing values
- Blue blocks: non-missing values
- Quickly identify problem areas

---

### Outliers & Constraints Report

**Purpose**: Detect statistical outliers in numeric data

#### Sections

##### Outliers Settings

**Admin Settings**:

- Survey ID
- Survey Key
- Enumerator ID

**Display Settings**:

- Display columns to show in report
- Minimum threshold (min non-missing values required)

**Outlier Columns Configuration**:
Click "Add Outlier Column" (+ button):

- **Search Type**: How to find columns
  - "exact": Specific column names
  - "contains": Partial match (e.g., "land" finds "land_acre", "land_rent")
  - "startswith": Prefix match
  - "endswith": Suffix match
  - "regex": Regular expression pattern

- **Select Columns**: Choose numeric columns to check

- **Detection Method**:
  - **IQR (Interquartile Range)**: Default, robust to extreme values
  - **Standard Deviation**: More sensitive to outliers

- **Multiplier**: Sensitivity threshold
  - IQR default: 1.5
  - SD default: 3.0
  - Lower values = more outliers detected

- **Soft Minimum** (optional): Values below automatically flagged

- **Soft Maximum** (optional): Values above automatically flagged

##### Outlier Statistics

Overview metrics:

- Variables checked
- Outlier variables (columns with outliers)
- Number of outliers found

##### Outlier Summaries

Column-level statistics table:

- Column name
- \# of values (non-missing)
- \# of outliers
- Min/Max values
- Mean/Median
- Standard deviation
- Interquartile range
- Lower/Upper bounds

##### Outlier Details Table

Record-level outlier information:

- Key column
- Survey ID
- Enumerator ID
- Column name
- Outlier value
- Column statistics
- Outlier reason
- Detection parameters

##### Inspect Outlier Columns

Visual analysis:

- Select outlier column to visualize
- **Statistics display**: All relevant metrics
- **Box Plot**: Distribution with outliers highlighted
- **Table**: All records with outlier indicators

##### Correcting or Accepting Flagged Values

Above each of the constraint violations and outlier inspection tables,
**Show only flagged values** (on by default) limits the table to flagged
values. Turn it off to see every checked value.

Each row of the constraint violations table and the outlier inspection table
starts with a **Review** button. Click it to open a correction form in a
dialog, with the KEY, column and current value filled in. Choose an action,
enter a reason and click "Apply":

- **modify value** or **remove value** corrects the data. The page reloads, and
  the flag is updated or disappears.
- **accept** records that the flagged value is correct. The flag is hidden
  and no longer counted in the metrics. Turn on "Show reviewed" to see
  accepted flags highlighted in green, with a Reviewed badge and the reason.

"Show reviewed" also highlights corrected values in green, with a Corrected
badge and the correction's reason. A corrected value that is now in range is
no longer flagged, so turn off "Show only flagged values" to see it. A
corrected value that is still flagged stays in the table and in the metrics
until it is fixed or accepted. The badge clears if the value changes again.

Turn on **Show only reviewed** to list only accepted and corrected values. While
it is on, the other two toggles are disabled.

Outlier and constraint acceptances are separate: accepting an outlier does not
accept a constraint violation on the same value. Accepting a **hard**
constraint violation needs an extra confirmation. An accepted flag comes back
if the value changes, or if you remove the acceptance on the Correct Data page.
Every entry appears in the Correction Log with source `outliers` or
`constraints`.

Corrections and acceptances apply to every row with the same KEY. If a KEY is
on more than one row with different values in the flagged column, Review shows
a warning instead of the form, because a correction would change all those
rows. Give each record a unique KEY in the source data first. The Duplicates
check lists duplicated KEYs.

---

### Enumerator Stats Report

**Purpose**: Monitor enumerator performance and data quality

#### Sections

##### Enumerator Settings

Configure parameters:

- **Date**: Submission date column
- **Form Version**: Survey version used
- **Survey ID**: Respondent identifier
- **Duration**: Interview length column
- **Enumerator**: Data collector column
- **Team**: Team/group assignment
- **Consent**: Consent column and value
- **Outcome**: Completion column and value

The report uses the consent and outcome settings as soon as you change them,
and again after every data refresh; there is nothing to apply. Each check
page keeps its own consent and outcome settings. The % consent and %
completed columns appear in the Enumerator Summary only once you choose both
a column and its values.

##### Columns in use, period and team

Under the settings, a line names the columns the report uses and the ones
not set yet. Below it:

- **Period** (Daily, Weekly, Monthly) and **Week starts on** set how
  Productivity and Statistics Over Time group submissions. One choice applies
  to both.
- **Team** shows one team only. Every section then uses that team's
  submissions, and Needs attention compares each enumerator with the rest of
  that team.

These choices are remembered for you, like the other filters. The line under
them shows the latest submission date ("Data as of") and how many
submissions, enumerators and teams are in view.

##### Overview

Four figures, each with what it compares with:

- **Active in the past 7 days**: enumerators with a submission in the 7 days
  up to today, out of all enumerators. Submissions dated after today and rows
  with no enumerator don't count. With **All teams** chosen it matches the
  Enumerator Stats row on Summary; with one team chosen it counts only that
  team, while Summary counts every team
- **Submissions in the past 7 days**: against the 7 days before
- **Submissions per enumerator**: the median of each enumerator's total, with
  who has the fewest and the most
- **Interview length**: the median, with the middle half of interviews (or
  the number of teams, without a duration column)

"The past 7 days" and "today" count from your computer's date, not the latest
submission in the data. If fieldwork has paused or the data hasn't been
refreshed, these counts can be 0.

##### Needs attention

The enumerators that one or more checks single out, most flags first, with
each reason in plain words. A **Flagged** reason is worth reviewing now; a
**Watch** reason is worth keeping an eye on.

Three figures sit above the list: **Flagged enumerators** and **Watch
enumerators** (with the number of flags and Watch reasons under each), and
**Enumerators listed** out of all enumerators in view. An enumerator with both
kinds of reason counts under both, so the first two can add up to more than
the third. Turn off **Show Flagged** or **Show Watch** to list only the other
kind; the figures still count both. The page remembers your choice.

Each row lists its Flagged reasons first and is labelled with its counts, such
as "2 flagged · 1 watch". Ten enumerators are shown; the rest are under
**more**. The line under the list names what was checked.

Reasons compare the enumerator with the rest of the team (or the chosen
team), so a project where everyone has a few outliers doesn't flag everyone.
Rates need at least 5 submissions. When consent or outcome is set up, interview
length and missing answers count only consented and completed interviews, since
refusals and partial interviews are short and sparse by nature; their reasons
say so ("over 20 completed interviews"), and missing answers can then differ
from the summary table's **% Total Missing**, which counts every submission.
Missing answers use **% Total Missing** when the project has missing codes,
and **% Null values** (blank answers only) when it has none.

| Reason | Flagged | Watch |
| --- | --- | --- |
| Activity | | No submission for 3 or more days before the latest submission in the data, and for at least 3× their usual gap between working days (so someone who works once a week isn't marked after a quiet few days) |
| Interview length | Median 60% or less of the rest of the team's median | 75% or less |
| Missing answers | 10 points and 2× above the rest of the team's median share | 5 points and 1.5× |
| Consent, Completion | 15 points or more below the rest of the team's median rate | 8 points |
| Form version | Any submission on an older version more than a day after the newest version's first submission. Versions compare as numbers, so 10 is newer than 9 | Older-version submissions only within a day of it: 24 hours, or the next day if the date column has no times (the release day itself doesn't count) |
| Response patterns | A High result | A Moderate result, or a High result on a low sample |
| Duplicates | Any record holding an unresolved duplicate ID | |
| GPS | 3 or more GPS outliers not yet accepted or corrected | 1 or 2 |
| Outliers, Constraints | 3 or more, at 2× the rest of the team's rate per submission, or any rate when the rest of the team has none | 1.5× |
| Backchecks | 3 or more mismatches, at 2× the rest of the team's rate per value compared, or any rate when the rest of the team has none | 1.5× |

Duplicates, Outliers, Constraints, GPS and Backchecks count only when those
checks are set up on the page, and use their own settings, corrections and
acceptances, so the numbers match their tabs. With a team chosen, they count
only issues on that team's submissions, so an enumerator who also works in
another team doesn't bring its issues along; a duplicate ID shared with
another team still counts. Duplicates counts records, not
IDs: an ID held by three records counts three times, so the enumerators'
records add up to **Records involved** on the Duplicates tab rather than to
its **Duplicate IDs**. Backcheck mismatches you attributed to the backchecker
or the respondent don't count. Issues on a record with no enumerator can't
appear on any row; a line under the list says how many each check has, so the
numbers still add up. If a check's numbers, or one of this page's reasons
(such as Activity or Response patterns), can't be computed, a message under
the list names it, the reason and where to review its settings; it drops out
of the **Checked** line, and the rest of the list still shows.

Changing the response pattern settings updates the list the next time the
page reloads, for example when you change the period or open another tab and
come back.

##### Enumerator Summary

Detailed performance by enumerator. Use the pills above the table to choose
what it shows:

- **Submissions**: first and last submission dates, submissions (total,
  today, this week, this month) and days worked
- **Missing Data**: the share of missing answers
- **Duration**: shortest, longest, mean and median interview
- **Form Version**: the form versions each enumerator used
- **Consent & Outcome**: % consent and % completed

Today, this week and this month are counted from your computer's date. Weeks
start on Monday.

##### Productivity

Submissions per enumerator in each period of the page's **Period**.

##### Column Statistics

Choose numeric **Columns** and the **Statistics** to show for each
enumerator (count, mean, median, min, max, std, 25th and 75th percentile).

##### Statistics Over Time

A table of one **Statistic** of one **Column** for each enumerator, period by
period, using the page's **Period**.

##### Response Patterns

The last section of the report. It compares each enumerator's answers with
the rest of the team (every other enumerator in view) to spot rounding,
answers anchored on a typical value, or one answer option dominating. With a
**Team** chosen, the rest of the team is the other enumerators in that team.

The section has three sub-tabs, one per check: **Digit Preference**, **Range
Compression** and **Categorical Response Patterns**. It needs the
**Enumerator** column and at least 2 enumerators.

###### Response pattern settings

The **Response pattern settings** expander at the top of the section holds
the settings all three checks share. Your choices are saved with the project.

- **Include**: tick each survey question to check. None are ticked at first.
  The ID, enumerator and team columns, date columns and GPS coordinates
  (names containing latitude, longitude, altitude or geopoint, a word lat,
  lon or lng, or ending in `-Accuracy`) aren't listed. A GPS-measured answer
  such as `plot_area_gps` is listed.
- **Inferred type**: integer if every answer is a whole number, otherwise
  continuous. Text columns are categorical.
- **Type**: the type the checks use. Change it if the inferred one is wrong,
  for example to categorical for a single-choice question stored as numeric
  codes. A text column of numbers can be set to integer or continuous;
  answers in it that aren't numbers are left out.

Each check uses the ticked variables of its type: **Digit Preference** and
**Range Compression** use integer and continuous variables, and
**Categorical Response Patterns** uses categorical ones. Check single-choice
questions: a question that allows several answers is compared one
combination of answers at a time.

**Minimum responses** sets how many non-missing answers a result needs:

- **Hide results below** (15 by default): enumerators with fewer answers get
  no result (N/A). Digit Preference's High sensitivity raises this to 100.
- **Warn below** (30 by default): results with fewer answers carry "Low
  sample size — treat results with caution."

Digit Preference counts an enumerator's answers across all the checked
variables together. Range Compression and Categorical Response Patterns
count each variable on its own, so a question an enumerator answered too
few times is skipped for that enumerator only, and their other questions are
still checked.

**Flag sensitivity** has one setting per check: **Digit Preference
sensitivity**, **Range Compression sensitivity** and **Categorical Response
Patterns sensitivity**. Each is High, Medium (the default) or Low. Higher
sensitivity flags smaller differences from the rest of the team. The line
under each setting, and at the top of each sub-tab, says what the current
level flags.

Missing codes, such as -99, are left out before types are inferred and
before anything is checked.

###### Reading the results

Each sub-tab lists the enumerators, the most notable first, with a **Flag**
for each:

- **High**: flagged at the chosen sensitivity. Consider reviewing their
  interviews.
- **Moderate**: one level higher sensitivity would flag them. Keep an eye on
  them. At High sensitivity there is no Moderate.
- **Low**: consistent with the rest of the team.
- **N/A**: too few answers, or nothing to compare with.

The first enumerator is selected. Select another row to see that
enumerator's detail, headed by their score and flag: a verdict in plain
words and a chart of the enumerator (dark green) against the **Rest of
team** (grey). Digit Preference and Range Compression also show figures;
Categorical Response Patterns shows a verdict and chart for each question.
Charts are always on a 0–100% scale, so they compare at a glance across
enumerators.

High and Moderate results also appear in [Needs attention](#needs-attention)
as **Flagged** and **Watch** reasons. A High result with fewer answers than
**Warn below** appears under **Watch** instead, marked "(low sample)".

###### Digit Preference

Checks whether an enumerator's numeric answers end in 0 or 5 more often than
the rest of the team's. The last digit of the whole-number part of each
answer is counted across the ticked integer and continuous variables
together, so each enumerator gets one result.

The **Ratio** is the enumerator's share of answers ending in 0 or 5 divided
by the rest of the team's: 1× is the same rate, and 1.5× means half as often
again.

| Sensitivity | Flagged (High) at | Responses needed |
| --- | --- | --- |
| High | 1.25× or more | 100 |
| Medium (default) | 1.5× or more | **Hide results below** (15) |
| Low | 2× or more | **Hide results below** (15) |

Moderate also needs the next level's responses: at Medium, a ratio of 1.25×
is Moderate only with at least 100 responses.

The table shows **Interviews**, **Responses**, **Ending in 0 or 5 (%)**,
**Rest of team (%)**, **Ratio** and **Flag**, highest ratio first. The detail
shows how often the enumerator's answers end in each digit 0–9 against the
rest of the team. When the enumerator is flagged, their 0 and 5 bars are
red-orange where they are above the rest of the team.

###### Range Compression

Checks whether an enumerator's numeric answers are spread much less widely
than the rest of the team's, as when an enumerator records a typical value
instead of asking. Each ticked integer and continuous variable is compared
on its own.

The **SD ratio** is the enumerator's standard deviation divided by the rest
of the team's: 1 is the same spread, and 0.5 is half as wide. Before the
standard deviations are taken, each side's answers are capped at its own 5th
and 95th percentiles, so one extreme answer can't dominate. An enumerator's
result is their lowest SD ratio on any variable, so one problem question is
never averaged away.

| Sensitivity | Flagged (High) at an SD ratio of |
| --- | --- |
| High | 0.65 or less |
| Medium (default) | 0.5 or less |
| Low | 0.35 or less |

The check looks at spread only. An enumerator whose answers are all higher
or lower than the rest of the team's, but spread as widely, isn't flagged.

The table shows **Interviews**, **Top variable** (the variable with the
narrowest spread compared with the rest of the team), **SD ratio** and
**Flag**, lowest SD ratio first. The detail's verdict names every flagged
variable. Choose a **Variable** (listed lowest SD ratio first) to see its
**Mean**, **Standard deviation** and **SD ratio**, and a histogram of the
enumerator's answers against the rest of the team's. The histogram spans the
rest of the team's 1st to 99th percentile; answers beyond it count in the end
buckets. The enumerator's bars are amber when that variable is flagged.
Whole-number answers get whole-number buckets, such as "10 to 19"; other
buckets read "1.50 to <3.50", up to but not including the upper value.

###### Categorical Response Patterns

Checks whether one answer option dominates an enumerator's answers compared
with the rest of the team's. Each ticked categorical question is compared on
its own.

For each option, the enumerator's share of answers is compared with the rest
of the team's. The gap is the difference in percentage points (pp). An
option only one side chose counts as 0% on the other side, so both
never-used and only-used options show up. A question's result is its largest
gap on any option, whether the enumerator chose it more or less often than
the rest of the team. An enumerator's result is their largest gap on any
question, so one badly asked question is enough to flag them.

| Sensitivity | Flagged (High) at a gap of |
| --- | --- |
| High | 15 pp or more |
| Medium (default) | 25 pp or more |
| Low | 35 pp or more |

The table shows **Interviews**, **Top question** (the question with the
largest gap), **Most over-chosen option** (on that question),
**Largest gap (pp)** and **Flag**, largest gap first. The detail shows one
card per question, largest gap first. A flagged question is labelled
**ANOMALY** and its verdict suggests checking how the enumerator asks it;
when the largest gap is on an option the enumerator avoids, the verdict also
names the option they chose instead. Each card's chart shows every option's
share for the enumerator and the rest of the team, with options in the order
of their values (codes 1, 2, 10). The enumerator's bars are red-orange on
options whose gap reaches the sensitivity's. Options show the values stored
in the data, such as numeric codes, not their labels.

###### When results don't show

Messages across the section:

| Message | What to do |
| --- | --- |
| Response patterns require an enumerator column | Choose the **Enumerator** column in the settings at the top of the page |
| Select one or more variables in the response pattern settings above to run these checks | Tick **Include** for one or more variables |
| Response patterns compare each enumerator with the rest of the team, so they need at least 2 enumerators | Choose **All teams**, or a team with more than one enumerator, or wait for more data |

Messages in a sub-tab, where *type* is numeric or categorical:

| Message | What to do |
| --- | --- |
| None of the selected variables are *type*, so the check has nothing to check | Tick variables of the check's type, or change their **Type** |
| None of the selected *type* variables can be checked for the check. See the notes above | Read the skipped-variable notes above the message |
| Every enumerator has fewer than *N* responses on the selected variables, so the check can't run yet | Lower **Hide results below** (or, for Digit Preference, the sensitivity), or wait for more data |

A variable that can't be checked is named in a note, "Skipped
**variable**: reason". Notes for the whole check sit at the top of the
sub-tab; notes for one enumerator sit under their detail.

| Reason | Meaning |
| --- | --- |
| no answers are numbers | A text column set to integer or continuous has no numbers in it |
| no responses | Every answer is blank or a missing code |
| no variation across the project | Everyone in view (the chosen team, if any) gave the same answer |
| observed range under 10 | Digit Preference only: the answers span less than 10 (such as number of children), so endings in 0 or 5 say little about rounding |
| fewer responses than the minimum | Range Compression and Categorical Response Patterns: the enumerator has fewer answers on this variable than **Hide results below** |
| no variation in the rest of the team's responses | Range Compression: the rest of the team's answers don't vary, so there is no spread to compare with |
| no responses from the rest of the team | Categorical Response Patterns: only this enumerator answered the question |

An enumerator without a result (N/A) gets a message in place of their
detail: they don't have enough responses, none of their variables could be
compared, or, for Digit Preference, none of the rest of the team's answers
end in 0 or 5.

---

### Descriptive Stats Report

**Purpose**: Understand variable distributions

#### Sections

##### Descriptive Stats Settings

Configure analysis:

- Select columns to analyze, then click **Apply Selection**
- Separate report per column

Each check page keeps its own column selection. After upgrading from a
version that shared one selection across pages, each page starts from that
shared selection, keeping only the columns in the page's dataset.

##### For Each Selected Column

**Basic Statistics Toggle**:

- ON: Show only count, mean, std, min, 25%, 50%, 75%, max
- OFF: Show extended statistics

**Table Type Selection**:

1. **One-Way Table**: Single variable distribution
2. **Two-Way Table**: Cross-tabulation with another variable
3. **Summary Statistics**: Descriptive statistics only

##### Visualizations

Depending on data type:

- Histograms (numeric)
- Bar charts (categorical)
- Box plots (numeric with groups)
- Frequency tables

---

### Backchecks Report

**Purpose**: Validate survey data against quality control visits

#### Sections

##### Back Checks Settings

Configure validation:

- **Survey ID**: Respondent identifier
- **Survey Key**: Unique row identifier
- **Enumerator**: Original data collector
- **Back Checker**: QC validator
- **Date**: Back check date
- **Backcheck target (%)**: Share of surveys to back check (e.g., 10%).
  Pre-filled from the page configuration. A value you enter here is saved and
  overrides the page configuration; clear it to fall back. If neither is set,
  10% is used and a warning is shown.
- **Error rate target (%)**: Optional. The highest acceptable error rate. In
  the enumerator and back checker statistics, every error rate and adjusted
  error rate above it is highlighted, each column on its own. Leave blank to
  highlight nothing.
- **Eligibility Filter**: Optional survey column and values that mark a survey
  eligible for back checks (e.g., `consent` in `1`). Only eligible surveys
  count towards coverage.

The comparison and coverage use the records kept by the **Records to Include**
filters in the Duplicates check: the survey filter for survey data and the
**Backcheck Records to Include** filter for back check data. When a filter is
set, the page says so, for example "Comparing 1,240 of 1,310 surveys (Records
to Include: interview_status == Complete)". Records whose survey ID is
duplicated, in the survey or the back check data, are left out of the
comparison and of coverage until the duplicate is resolved.

##### Backchecks Summary

A row of counts (survey observations, back check observations, enumerators and
back checkers) and **Mismatches Attributed**, the share of mismatches given an
error source (see [Attributing Mismatches](#attributing-mismatches)). Then a
**Targets** section with two metrics side by side:

- **Backcheck Coverage**: Share of eligible survey IDs (leaving out
  duplicated IDs) with a matching back check, and how many points it is
  above or below the target. It is calculated before any back check columns
  are configured.
- **Backchecks vs Expected**: When the page configuration sets the target
  number of survey responses, back checks done against the back checks
  expected (survey target × target %, rounded up), and how many back checks
  above or below that it is. Values over 100% are shown as is.

Below the targets, an **Error Rates** section has one card for the total error
rate and one for each category. Each card shows mismatches ÷ values compared
over every back check. Its grey delta is the enumerator adjusted error rate,
and the card's help gives the back checker adjusted error rate (see
[Attributing Mismatches](#attributing-mismatches)). A category with no values
compared shows N/A, with "No values compared" in place of the delta. The cards
appear once back check columns are configured.

**Add Back Check Columns**:
Click "Add a back check column" (+ button):

- **Column**: Variable to validate
- **Category**: Grouping (1, 2, 3 for analysis)
- **OK Range**: Acceptable difference for numeric values
- **Comparison Condition**:
  - "ignore_missing_values": Skip if missing in either dataset
  - "compare_all": Compare all, including missing

##### Back Check Trends by Category

Metrics per category:

- Number of columns
- Number of values compared
- % discrepancies found

##### Error Trends

Visualize error rates over time:

- Line chart showing % discrepancies
- Filter by category
- Toggle time period (Daily, Weekly, Monthly)

##### Column Statistics

Detailed column-level validation:

- Column name
- Data type
- Category
- \# surveys, backchecks, compared
- \# different values
- Error rate (%)
- \# mismatches attributed to the enumerator, the back checker and the
  respondent, and \# still unattributed (there is no adjusted rate per column)

##### Enumerator Statistics

Performance by original enumerator:

- Enumerator ID
- Surveys: eligible unique submissions
- Backchecks: how many of those were back checked
- Coverage % and points vs target (coverage below target is highlighted;
  enumerators with no back checks show 0%)
- \# values compared
- \# different values
- Error rate (%) and adjusted error rate (%), by category and in total

##### Back Checker Statistics

Performance by validator:

- Back Checker ID
- Backchecks: unique surveys back checked
- \# values compared
- \# discrepancies
- Error rate (%) and adjusted error rate (%), by category and in total

##### Comparison Details

Record-level validation results:

- Survey ID
- Enumerator
- Back Checker
- Survey value
- Back check value
- Comparison result
- Error source, for mismatches
- Column name

##### Attributing Mismatches

Back check results measure how well data was collected, so the Back Checks
page never changes survey or back check data. There is no way to accept a
mismatch as valid or to replace a survey value with the back check value.
Expected differences, such as "Don't know" against "Refused", belong in the
exclude and no-differences lists in the settings. The comparison uses the
corrected survey data, so corrections made on the Correct Data page are
reflected.

What you can record is who caused each mismatch:

- **Enumerator**: the survey value is wrong.
- **Backchecker**: the back check value is wrong. A note is required.
- **Respondent**: the respondent gave different answers. A note is required.
- **Unattributed**: no source yet. Every mismatch starts here, and choosing it
  clears an earlier attribution.

Click **Review** on a mismatch in the Comparison Details table to open the
attribution dialog. It shows the survey and back check values, which you
can't edit. To attribute several mismatches at once, select their rows, then
click **Review** on one of the selected rows. Only mismatches can be
attributed.

Each attribution records your reviewer name and the date. The latest
attribution for a mismatch applies only while the survey and back check values
are the ones you attributed. If either value changes, the mismatch is
Unattributed again; if the values now match, there is no mismatch to
attribute. The **Attribution log** expander below the table lists every
attribution, newest first, including the ones later replaced.

Attribution never changes the mismatch counts or the regular error rate. It
only affects the **adjusted error rate**, which has the same denominator as
the error rate (values compared):

- Enumerator adjusted error rate = (mismatches − Backchecker − Respondent) ÷
  values compared
- Back checker adjusted error rate = (mismatches − Enumerator − Respondent) ÷
  values compared

Unattributed mismatches always count against both. For example, an enumerator
with 10 values compared and 4 mismatches, 1 attributed to the respondent and 1
to the back checker, has an error rate of 40% and an adjusted error rate of
20%.

Above Comparison Results Details, a warning counts the duplicate survey IDs,
duplicate back check IDs and unmatched back check IDs that are left out of the
comparison. Resolve them in the **Backcheck data** or **Survey data** view of
the Duplicates check; a resolved record is compared again.

---

### GPS Checks Report

**Purpose**: Validate GPS coordinate quality

#### Sections

##### GPS Settings

Configure GPS validation:

- **Date**: Submission date
- **Survey Key**: Unique identifier
- **Survey ID**: Respondent identifier
- **Enumerator**: Data collector

**GPS Column Configuration**:

- Toggle "Data contains GPS column(s)"

**Option A: Separate Lat/Lon Columns**:

- Toggle "GPS has latitude and longitude columns"
- Select latitude column
- Select longitude column (a different column from latitude)
- Select accuracy column (optional)

**Option B: Combined GPS Column**:

- Select single GPS column (format: "lat, lon")
- Select accuracy column (optional)

##### GPS Overview

Quality metrics:

- Total GPS records
- Valid coordinates
- Invalid coordinates
- Accuracy statistics

##### GPS Quality Issues

Identify problems:

- Missing coordinates
- Out-of-range values (lat: -90 to 90, lon: -180 to 180)
- Low accuracy readings
- Duplicate locations

##### GPS Visualization

Map display:

- Interactive map with all GPS points
- Color-coded by quality
- Click points for details
- Identify geographic outliers

##### Correcting or Accepting GPS Outliers

Each row of the outliers table (expand **View Outliers Data**) starts with a
**Review** button. Click it to open a correction form in a dialog, with the
KEY and its latitude and longitude filled in. Choose an action, enter a reason
and click "Apply":

- **modify coordinates** sets a new latitude and longitude. Latitude must be
  between -90 and 90 and longitude between -180 and 180.
- **remove coordinates** clears the configured latitude and longitude columns.
  Accuracy and altitude are kept.
- **remove observation** removes the record from the dataset, so it
  disappears from every GPS section.
- **accept** records that the location is correct.

Modifying or removing coordinates writes two Correction Log entries, one for
latitude and one for longitude, with the same reason. Both are applied or
neither is. Every entry has source `gps`. The page reloads after a save.

Accepted outliers are hidden from the table and are not counted in
**Outliers Detected**, here or on Summary's GPS Checks row. Without a Mapbox
token the outliers section still shows its counts and table, but no map.
Remembered **Number of Neighbors** values that no longer fit the data, for
example more neighbours than points, go back to the default. On the map
accepted outliers are drawn in green and labelled
Accepted. Turn on **Show reviewed** to list them in the table, highlighted in
green, with the reason. An acceptance lapses, and the point is flagged again,
if either coordinate changes. You can also remove the acceptance on the Correct
Data page.

Corrections need separate latitude and longitude columns. For a configuration
that stores both in one column, the only action offered is **remove
observation**, and a KEY on more than one row can't be reviewed. For separate
columns, as on the outliers page, a KEY on more than one row with different
coordinates can't be reviewed here. An acceptance applies to every GPS
configuration that uses the same latitude and longitude columns. Outliers
can't be reviewed if the Survey KEY column is named `review status` or
`review reason`.

---

## Demo Mode

### What is Demo Mode?

Demo Mode is an interactive guided tutorial that walks you through all DataSure features using realistic household survey data from rural India.

### Demo Data

**Survey Dataset** (132 records):

- Household demographics
- Income and expenditure
- Land ownership
- Education access
- Living conditions

**Backcheck Dataset** (30 records):

- Quality control validation visits
- Matched to survey records by household ID

**Intentional Quality Issues**:

- Missing data patterns
- Duplicate household IDs
- Income outliers
- Inconsistent responses

### Starting Demo Mode

1. Launch DataSure
2. On the Start page, find the **DataSure Demo** row and click **Start
   Demo**. The demo data loads and the demo opens on Import Data.
3. Follow the step-by-step guidance on each page

The first time, an introduction to the demo is shown above the row. Once the
demo exists, the row offers three buttons instead:

- **Resume**: Reopens the demo on Import Data. Your work is kept.
- **Restart**: Asks you to confirm, then deletes everything in the demo
  project (the `cache/demoproject/` folder): imported and prepared data, data
  preparation steps, corrections, check pages and their settings. The demo
  data is loaded again and the demo starts from the beginning. This cannot be
  undone. If the reset fails, the row shows "Failed to reset the demo. Close
  any other DataSure windows and try again."
- **Export**: Opens the same export dialog as **Export configuration** on
  other projects (see [Copying a Project's Setup](#copying-a-projects-setup)).

### Demo Help in the Sidebar

While the demo is open, the sidebar shows a **Demo Help** section with the
current step ("Current Step: N of 7"), its title and description, and two
buttons:

- **Restart Demo**: The same confirmation and reset as **Restart** on the
  Start page.
- **Exit Demo**: Leaves the demo and opens the Start page. Your demo work is
  kept, so you can **Resume** later.

### Demo Progress Indicator

At the top of each page, see:

- Current step highlighted
- Completed steps (✓ checkmark)
- Future steps (grayed out)
- Step titles and icons

### Demo Instructions

Demo guidance appears as blue callouts next to the parts of the page it
describes, and as expandable "**Learn More:**" sections with a blue
background. They cover:

- Step-by-step instructions
- Best practices
- What to expect next

The guidance also walks you through setting your **Reviewer name**, editing
and removing a check configuration, what SurveyCTO import involves, exporting
the demo's configuration, and excluding reviewer names from the replication
package.

### Completing the Demo

The demo ends on its last step, the Export Replication Package page (step 7
of 7). After you click **Build Replication Package** (and, for a package
with personal data, check the PII confirmation box):

- Balloons appear once per demo run
- A **Demo Complete!** message is shown, with two options:
  - **Restart Demo**: Asks you to confirm, then resets the whole demo as
    **Restart** does and reopens Import Data
  - **Create Real Project**: Leaves the demo and opens the Start page, where
    you can create a project with your own data

---

## Best Practices

### Data Import

1. **Use Consistent Naming**:
   - Dataset aliases should be descriptive
   - Example: "baseline_survey", "midline_survey", "backchecks_wave1"

2. **Verify Data Structure**:
   - Check column names and types
   - Preview first 100 rows
   - Verify expected row count

3. **SurveyCTO Integration**:
   - Use form IDs, not form names
   - Consider date range filters for large datasets
   - Include attachments only if needed (slow)

### Data Preparation

1. **Date Columns**:
   - Always convert date strings to datetime format
   - Use consistent date format across datasets
   - Verify timezone handling

2. **ID Columns**:
   - Create unique key column if none exists
   - Use consistent ID format (no spaces, special characters)
   - Document ID generation method

3. **Track Changes**:
   - Review preparation log regularly
   - Document why transformations were made
   - Test on small subset first

### Quality Check Configuration

1. **Key Column Requirements**:
   - Must be unique for every row
   - No missing values
   - Stable (doesn't change)

2. **ID vs Key**:
   - **Key**: Unique per row (like UUID)
   - **ID**: Unique per respondent (may repeat)
   - Both are needed for most checks

3. **Backcheck Dataset**:
   - Must have matching ID column
   - Should be subset of main survey
   - Date column recommended

### Report Settings

1. **Configure Once, Use Everywhere**:
   - Settings persist across sessions
   - Update when data structure changes
   - Document non-standard settings

2. **Missing Data Codes**:
   - Define all codes used in survey
   - Be consistent across forms
   - Document in survey codebook

3. **Outlier Detection**:
   - Start with default multipliers (IQR: 1.5, SD: 3.0)
   - Adjust based on domain knowledge
   - Use soft min/max for known ranges

### Data Corrections

1. **Always Document**:
   - Provide detailed correction reason
   - Reference investigation notes
   - Set a **Reviewer name** in the sidebar so the log shows who made each
     entry; the date and source are recorded for you

2. **Correct Where the Flag Is**:
   - Review flagged values from the Outliers and GPS Checks pages, and
     resolve ID problems in the Duplicates check cards
   - Use the Correct Data page for records no check flagged, and to undo
     corrections and acceptances

3. **Accept Only What You Have Checked**:
   - Accept a flagged value only after confirming it with the field team or
     the respondent, and say how in the reason
   - Accept a hard constraint violation only when the bound itself is wrong
     for this record
   - Use **Show reviewed** now and then to look over what has been accepted

4. **Keep Back Check Results Honest**:
   - Back check mismatches can't be corrected or accepted; attribute each one
     to the Enumerator, Backchecker or Respondent instead
   - Report the regular error rate next to the adjusted error rate
   - In the note, say how you know who caused the mismatch

5. **Resolve IDs Before Comparing**:
   - Use **Records to Include** for repeat visits that legitimately share an
     ID, rather than dropping them
   - Resolve the remaining duplicate and unmatched IDs in the Duplicates check
     so they are included in the back check comparison

6. **Verify After Correction**:
   - Open the report again and confirm the issue is resolved
   - Check the Correction Log for entries whose Status is not `Successful`,
     for example after new data is imported
   - Check for new issues created

7. **Correction Workflow**:
   - Identify issue in quality report
   - Investigate root cause
   - Apply correction with documentation
   - Verify resolution
   - Update enumerator if needed

### Team Collaboration

1. **Project Organization**:
   - One project per survey wave
   - Consistent naming convention
   - Regular backups

2. **Quality Check Frequency**:
   - Daily during active data collection
   - Weekly for ongoing monitoring
   - After each data refresh

3. **Communication**:
   - Share quality reports with team
   - Alert enumerators to systematic issues
   - Document all correction decisions

---

## Additional Resources

### Getting Help

- **Documentation**: [DataSure How-To Guide](https://data.poverty-action.org/data-quality/datasure/how-to-datasure.html)
- **GitHub Issues**: [Report bugs and request features](https://github.com/PovertyAction/datasure/issues)
- **Email Support**: <researchsupport@poverty-action.org>

### Further Reading

- High-Frequency Checks best practices
- Survey data quality standards
- IPA Data Management resources

---

**Document Version**: 1.2
**Last Updated**: October 2026
**DataSure Version**: 1.2.0
