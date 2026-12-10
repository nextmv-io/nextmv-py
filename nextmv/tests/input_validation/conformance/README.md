# Input validation conformance cases

Each folder here is one case for the input validation rule language (v1.1).
The cases are plain data, so every implementation of the language can run them
and must produce the same output.

A case folder holds:

- `rules.yaml`: the `validation` object, as it appears in `app.yaml` under
  `configuration.content.validation`. Read it as YAML 1.2 (core schema), or
  make sure dates stay strings; the cases quote date strings anyway.
- `input/`: the run input files. A rule's `file` names a path inside this
  folder.
- `workbook.json` (optional): a description of an XLSX workbook to generate
  into `input/` before the case runs (see below). Workbooks are generated, not
  committed, so that every implementation can create the same file.
- `expected.json`: the expected report (`summary`, `rules`, `findings`),
  written like `JSON.stringify(report, null, 2)` plus a final newline.
- `case.json` (optional): `{"format": "json", "document": "<file>"}` marks a
  JSON-format run, where that file is the input's single JSON document. Its
  locations use the file name.

To run a case, validate `input/` (or the single document) against `rules.yaml`,
write the report as JSON and compare it with `expected.json`. The order of
`rules` and `findings` is part of the result.

## Generated workbooks (`workbook.json`)

```json
{
  "file": "input.xlsx",
  "date1904": false,
  "sheets": [
    {
      "name": "events",
      "rows": [
        ["id", "at"],
        ["noon", { "number": 46204.5, "format": "yyyy-mm-dd hh:mm" }],
        ["plain", 46204],
        ["empty", null]
      ]
    }
  ]
}
```

- `file`: the name of the workbook inside `input/`.
- `date1904`: `true` for the 1904 date system (`workbookPr date1904="1"`).
- `sheets`: the sheets in order. `rows` lists the rows from row 1; each row
  lists its cells from column A:
  - a string is a text cell (shared or inline string);
  - a number is a number cell with the General format;
  - `true`/`false` is a boolean cell;
  - `null` is an empty cell (no `<c>` element);
  - `{"number": n, "format": "code"}` is a number cell whose style uses the
    number format `code` (a custom format, or the built-in format with the
    same code). Excel dates are written this way, as serial numbers, so the
    stored values do not depend on the generator.

`../test_conformance.py` runs every case against this package and generates
the workbooks with openpyxl. The cases are shared with the other
implementations of the language. Set `UPDATE_CONFORMANCE=1` to rewrite the
expected files from this package after an intended change, and review the
diff.
