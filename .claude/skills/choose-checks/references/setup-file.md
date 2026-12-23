# Rules in a setup file

`datasure project export` writes the file. Change only what was agreed, and keep the
rest as it is: `apply` replaces a report's rules with the ones in the file, so a
rule you delete is removed. `apply` tests every change, and refuses a setting it doesn't
know or can't read. `check_table_schemas` only describes the columns; leave it alone.

Each report is an item in `pages`. Its columns are in `config`, its rules in
`check_tables`, and the choices in each check's settings in `settings`.

```json
{
  "pages": [
    {
      "config": {"page_name": "Baseline HFC", "survey_data_name": "survey"},
      "check_tables": {"outliers": [], "gps_columns": [], "backchecks": []},
      "settings": {}
    }
  ]
}
```

## Outliers and limits: `check_tables.outliers`

One item per rule. The same item holds the outlier test and the limits.

```json
{
  "search_type": "exact",
  "pattern": null,
  "column_name": ["land_acre"],
  "grouped_columns": false,
  "locked": true,
  "outlier_enabled": true,
  "outlier_method": "Interquartile Range (IQR)",
  "outlier_multiplier": 1.5,
  "outlier_threshold": 20,
  "hard_min": 0.0,
  "soft_min": null,
  "soft_max": 50.0,
  "hard_max": null
}
```

- `column_name`: columns that share the rule. They must hold numbers.
- `grouped_columns`: `true` compares the columns together, for the same question asked
  about several plots or members.
- `outlier_method`: `"Interquartile Range (IQR)"` (multiplier 1.5) or
  `"Standard Deviation (SD)"` (multiplier 3).
- `outlier_threshold`: fewest answers needed to look for outliers.
- `outlier_enabled`: `false` uses only the limits.
- Limits are `null` when there is none.
- Name the columns with `"search_type": "exact"`. Patterns aren't looked up again when
  the form changes.

## GPS: `check_tables.gps_columns`

```json
{
  "alias": "home",
  "format_type": "separate",
  "delimiter": null,
  "gps_column": null,
  "latitude_column": "gps_latitude",
  "longitude_column": "gps_longitude",
  "altitude_column": null,
  "accuracy_column": null
}
```

## Backchecks: `check_tables.backchecks`

The report needs a backcheck dataset and an ID column. The column must have the same
name in both datasets.

```json
{
  "search_type": "exact",
  "pattern": null,
  "column_name": ["age"],
  "category": 1,
  "ok_range_type": "number",
  "ok_range_values": [-1, 1],
  "ttest": false,
  "prtest": false,
  "signrank": false,
  "reliability": false
}
```

- `category`: 1, 2 or 3.
- `ok_range_type`: `"number"`, `"percentage"` or `null`. It is saved, but doesn't
  change the error rate in this version.

## Missing codes: `missing_codes`

For the whole project, at the top level of the file. Both values are text.

```json
{
  "missing_codes": [
    {"label": "Don't know", "codes": "-99"},
    {"label": "Refused", "codes": "-88,-98"}
  ]
}
```
