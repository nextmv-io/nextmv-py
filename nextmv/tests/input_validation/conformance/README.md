# Input validation conformance cases

Each folder here is one case for the input validation rule language (v1). The
cases are plain data, so every implementation of the language can run them and
must produce the same output.

A case folder holds:

- `rules.yaml`: the `validation` object, as it appears in `app.yaml` under
  `configuration.content.validation`.
- `input/`: the run input files. A rule's `file` names a path inside this
  folder.
- `expected.json`: the expected report (`summary`, `rules`, `findings`).
- `case.json` (optional): `{"format": "json", "document": "<file>"}` marks a
  JSON-format run, where that file is the input's single JSON document. Its
  locations use the file name.

To run a case, validate `input/` (or the single document) against `rules.yaml`,
write the report as JSON and compare it with `expected.json`. The order of
`rules` and `findings` is part of the result.

`../test_conformance.py` runs every case against this package. The cases are
shared with the other implementations of the language; do not change
`expected.json` to make an implementation pass.
