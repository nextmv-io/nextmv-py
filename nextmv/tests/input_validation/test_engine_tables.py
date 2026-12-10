"""Checks on tables (CSV files and XLSX sheets), run on in-memory rows."""

from nextmv.input_validation._dates import LocalDateTime
from nextmv.input_validation._in_memory import run_in_memory

SOURCES = {"stops": {"file": "input.csv"}}


def run(rules, rows, **extra):
    return run_in_memory({"sources": SOURCES, "rules": rules, **extra}, tables={"input.csv": rows})


def messages(report):
    return [finding["message"] for finding in report["findings"]]


def test_required_reports_missing_and_blank_cells_not_empty_rows():
    report = run(
        [{"name": "id", "in": "stops", "column": "id", "required": True}],
        [["id", "x"], ["a", 1], ["  ", 2], ["", ""], [None, 3]],
    )
    assert report["rules"][0]["checked"] == 3
    assert report["rules"][0]["failed"] == 2
    assert [f["location"]["row"] for f in report["findings"]] == [3, 5]
    assert report["findings"][0]["message"] == "value is missing"
    assert "value" not in report["findings"][0]


def test_type_converts_strictly():
    report = run(
        [{"name": "t", "in": "stops", "column": "n", "type": "integer"}],
        [["n"], ["42"], [42.0], ["42.0"], ["42.5"], ["4e1"], [7]],
    )
    assert [f["value"] for f in report["findings"]] == ["42.5", "4e1"]
    assert messages(report)[0] == 'value "42.5" is not an integer'


def test_type_supports_every_type():
    rows = [["v"], ["1.5"], ["true"], ["2024-02-30"], ["x"]]
    failed = [
        run([{"name": value_type, "in": "stops", "column": "v", "type": value_type}], rows)["rules"][0]["failed"]
        for value_type in ["number", "boolean", "date", "datetime", "string"]
    ]
    assert failed == [3, 3, 4, 4, 0]


def test_type_datetime():
    report = run(
        [{"name": "d", "in": "stops", "column": "v", "type": "datetime"}],
        [
            ["v"],
            ["2024-01-31T10:00:00Z"],
            ["2024-01-31 10:00"],
            ["2024-01-31T10:00:00.5+01:00"],
            ["2024-01-31"],
            ["2024-01-31T10:00:00.5+0100"],
        ],
    )
    assert [f["value"] for f in report["findings"]] == ["2024-01-31", "2024-01-31T10:00:00.5+0100"]


def test_type_accepts_native_excel_dates():
    report = run(
        [{"name": "d", "in": "stops", "column": "d", "type": "date"}],
        [["d"], [LocalDateTime(2024, 1, 2)], ["2024-01-03"]],
    )
    assert report["rules"][0]["checked"] == 2
    assert report["rules"][0]["failed"] == 0


def test_range_handles_bounds_exclusive_bounds_and_dates():
    report = run(
        [
            {"name": "lon", "in": "stops", "column": "lon", "range": [-180, 180]},
            {"name": "pos", "in": "stops", "column": "lon", "range": {"min": 0, "exclusive_min": True}},
            {"name": "day", "in": "stops", "column": "day", "range": {"min": "2024-01-01", "max": "2024-12-31"}},
        ],
        [["lon", "day"], [190.2, "2025-01-01"], [0, "2024-06-01"], ["abc", ""]],
    )
    assert messages(report) == [
        "value 190.2 is out of range [-180, 180]",
        'value "abc" is out of range [-180, 180]',
        "value 0 must be greater than 0",
        'value "abc" must be greater than 0',
        'value "2025-01-01" is out of range [2024-01-01, 2024-12-31]',
    ]


def test_range_exclusive_bound_values():
    report = run(
        [{"name": "r", "in": "stops", "column": "v", "range": {"exclusive_min": 0, "exclusive_max": 10}}],
        [["v"], [0], [5], [10]],
    )
    assert messages(report) == [
        "value 0 must be greater than 0 and less than 10",
        "value 10 must be greater than 0 and less than 10",
    ]


def test_range_on_native_dates():
    report = run(
        [{"name": "r", "in": "stops", "column": "d", "range": {"max": "2026-11-30"}}],
        [["d"], [LocalDateTime(2026, 12, 1, 9)], [LocalDateTime(2026, 11, 1)]],
    )
    assert report["findings"][0]["value"] == "2026-12-01T09:00"
    assert messages(report) == ['value "2026-12-01T09:00" must be at most 2026-11-30']


def test_one_of_supports_case_insensitive():
    report = run(
        [
            {"name": "a", "in": "stops", "column": "k", "one_of": ["pickup", "delivery"]},
            {"name": "b", "in": "stops", "column": "k", "one_of": ["pickup", "delivery"], "case_insensitive": True},
        ],
        [["k"], ["pickup"], ["PICKUP"], ["drop"]],
    )
    assert [r["failed"] for r in report["rules"]] == [2, 1]
    assert messages(report)[0] == 'value "PICKUP" is not one of pickup, delivery'


def test_one_of_matches_numbers_and_text():
    report = run(
        [{"name": "a", "in": "stops", "column": "k", "one_of": [1, 2.5, True]}],
        [["k"], ["1.0"], [2.5], ["true"], ["3"]],
    )
    assert messages(report) == ['value "3" is not one of 1, 2.5, true']


def test_pattern_matches_and_rejects_lookaround_and_backreferences():
    report = run(
        [
            {"name": "p", "in": "stops", "column": "v", "pattern": "^v-[0-9]+$"},
            {"name": "look", "in": "stops", "column": "v", "pattern": "^(?=v)"},
            {"name": "back", "in": "stops", "column": "v", "pattern": "(a)\\1"},
        ],
        [["v"], ["v-1"], ["x-2"]],
    )
    assert report["rules"][0]["failed"] == 1
    assert '"pattern" uses a lookahead "(?=", which is not supported' in messages(report)
    assert '"pattern" uses a backreference "\\1", which is not supported' in messages(report)
    assert next(r for r in report["rules"] if r["rule"] == "look")["skipped"] is True


def test_length_counts_characters():
    report = run(
        [{"name": "l", "in": "stops", "column": "v", "length": {"min": 2, "max": 3}}],
        [["v"], ["a"], ["ab"], ["abcd"], ["äö"]],
    )
    assert report["rules"][0]["failed"] == 2
    assert messages(report)[0] == 'length 1 of value "a" must be between 2 and 3'


def test_unique_reports_the_first_occurrence_also_by_several_columns():
    report = run(
        [
            {"name": "u", "in": "stops", "column": "id", "unique": True},
            {"name": "ub", "in": "stops", "unique": {"by": ["id", "day"]}},
        ],
        [["id", "day"], ["a", 1], ["b", 1], ["a", 2], ["a", 1]],
    )
    assert messages(report) == [
        'value "a" is a duplicate (first seen in row 2)',
        'value "a" is a duplicate (first seen in row 2)',
        'value ["a",1] is a duplicate (first seen in row 2)',
    ]
    assert report["findings"][2]["value"] == ["a", 1]


def test_unique_treats_number_text_as_numbers():
    report = run(
        [{"name": "u", "in": "stops", "column": "id", "unique": True}],
        [["id"], [1], ["1.0"], ["007"], [7]],
    )
    assert messages(report) == ['value "1.0" is a duplicate (first seen in row 2)']


def test_count_counts_data_rows_and_an_empty_selection_counts_as_0():
    report = run(
        [
            {"name": "c", "in": "stops", "count": {"min": 1, "max": 2}},
            {"name": "none", "in": "stops", "where": {"column": "id", "equals": "zzz"}, "count": {"min": 1}},
        ],
        [["id"], ["a"], ["b"], ["c"]],
    )
    assert messages(report) == ["found 3 rows, expected between 1 and 2", "found 0 rows, expected at least 1"]
    assert report["findings"][0]["location"] == {"file": "input.csv", "display": "input.csv"}
    assert report["findings"][0]["value"] == 3


def test_exists_in_looks_up_another_sheet_even_when_it_is_read_later():
    report = run_in_memory(
        {
            "sources": {
                "stops": {"file": "in.xlsx", "sheet": "stops"},
                "vehicles": {"file": "in.xlsx", "sheet": "vehicles"},
            },
            "rules": [
                {"name": "e", "in": "stops", "column": "vehicle", "exists_in": {"in": "vehicles", "column": 1}},
            ],
        },
        tables={"in.xlsx": {"stops": [["vehicle"], ["v1"], ["v9"], ["1"]], "vehicles": [["id"], ["v1"], [1.0]]}},
    )
    assert messages(report) == ['value "v9" is not found in vehicles › column 1']
    assert report["findings"][0]["location"]["display"] == 'in.xlsx, sheet "stops", row 3, column A ("vehicle")'


def test_compare_holds_within_a_row_and_skips_empty_sides():
    report = run(
        [{"name": "c", "in": "stops", "compare": {"left": "a", "op": "<=", "right": "b"}}],
        [["a", "b"], [1, 2], [3, 2], ["", 1], ["2024-01-02", "2024-01-01"]],
    )
    assert report["rules"][0]["checked"] == 3
    assert report["rules"][0]["failed"] == 2
    assert messages(report)[0] == "a 3 is not <= b 2"
    assert report["findings"][0]["location"] == {"file": "input.csv", "display": "input.csv, row 3", "row": 3}


def test_supports_every_compare_operator():
    failed = [
        run(
            [{"name": op, "in": "stops", "compare": {"left": "a", "op": op, "right": "b"}}],
            [["a", "b"], [1, 1], [1, 2]],
        )["rules"][0]["failed"]
        for op in ["==", "!=", "<", "<=", ">", ">="]
    ]
    assert failed == [1, 1, 1, 0, 2, 1]


def test_column_positions_and_lists_apply_the_check_to_each_column():
    report = run(
        [{"name": "r", "in": "stops", "column": [1, "b"], "range": [0, 10]}],
        [["a", "b"], [11, 5], [5, 12]],
    )
    assert [f["location"]["display"] for f in report["findings"]] == [
        'input.csv, row 2, column 1 ("a")',
        'input.csv, row 3, column 2 ("b")',
    ]


def test_honours_header_row():
    report = run_in_memory(
        {
            "sources": {"s": {"file": "x.csv", "header_row": 2}},
            "rules": [{"name": "r", "in": "s", "column": "v", "range": [0, 1]}],
        },
        tables={"x.csv": [["title"], ["v"], [5]]},
    )
    assert report["findings"][0]["location"]["row"] == 3


# where, mostly and empty values


WHERE_ROWS = [["kind", "w"], ["pickup", 20], ["delivery", 20], ["", 20], ["pickup", ""]]


def _where_failed(where):
    return run([{"name": "w", "in": "stops", "column": "w", "range": [0, 10], "where": where}], WHERE_ROWS)["rules"][0][
        "failed"
    ]


def test_where_compare_conditions():
    assert _where_failed({"column": "kind", "equals": "pickup"}) == 1
    assert _where_failed({"column": "kind", "not_equals": "pickup"}) == 1
    assert _where_failed({"column": "kind", "one_of": ["delivery", "x"]}) == 1
    assert _where_failed({"column": "w", "gt": 15}) == 3
    assert _where_failed({"column": "w", "gte": 20}) == 3
    assert _where_failed({"column": "w", "lt": 20}) == 0
    assert _where_failed({"column": "w", "lte": 20}) == 3


def test_where_all_any_not():
    assert _where_failed({"not": {"column": "kind", "equals": "pickup"}}) == 2
    assert _where_failed({"any": [{"column": "kind", "one_of": ["delivery"]}, {"column": "w", "gt": 15}]}) == 3
    assert _where_failed({"all": [{"column": "kind", "equals": "pickup"}, {"column": "w", "lte": 30}]}) == 1
    assert _where_failed({"all": []}) == 3
    assert _where_failed({"any": []}) == 0


def test_where_empty_semantics():
    # a comparison with an empty value is false, also under not_equals
    assert _where_failed({"column": "kind", "empty": True}) == 1
    assert _where_failed({"column": "kind", "not_empty": True}) == 2
    assert _where_failed({"column": "kind", "empty": False}) == 2
    assert _where_failed({"column": "kind", "not_empty": False}) == 1
    assert _where_failed({"column": "kind", "not_equals": "x"}) == 2


def test_where_errors_are_warnings():
    report = run(
        [
            {"name": "a", "in": "stops", "column": "w", "range": [0, 1], "where": {"column": "kind", "like": "x"}},
            {"name": "b", "in": "stops", "column": "w", "range": [0, 1], "where": {"path": ".x", "equals": 1}},
            {"name": "c", "in": "stops", "column": "w", "range": [0, 1], "where": {"column": "kind"}},
        ],
        WHERE_ROWS,
    )
    assert messages(report) == [
        '"where" uses unsupported condition "like"',
        'a "where" condition on a table needs "column"',
        '"where" needs a condition (equals, one_of, gt, empty, ...)',
    ]
    assert all(r["skipped"] for r in report["rules"])


def test_mostly_passes_the_rule_but_still_reports_the_failures_as_warnings():
    rows = [["v"], *[[1] for _ in range(99)], [50]]
    report = run([{"name": "m", "in": "stops", "column": "v", "range": [0, 10], "mostly": 0.99}], rows)
    assert report["rules"][0]["passed"] is True
    assert report["rules"][0]["checked"] == 100
    assert report["rules"][0]["failed"] == 1
    assert report["findings"][0]["severity"] == "warning"
    assert report["summary"] == {"errors": 0, "warnings": 1, "failed_rules": 1}


def test_mostly_fails_the_rule_below_the_threshold():
    report = run([{"name": "m", "in": "stops", "column": "v", "range": [0, 10], "mostly": 0.9}], [["v"], [1], [50]])
    assert report["rules"][0]["passed"] is False
    assert report["findings"][0]["severity"] == "error"


def test_invalid_mostly_is_a_warning():
    report = run([{"name": "m", "in": "stops", "column": "v", "range": [0, 10], "mostly": 1.5}], [["v"], [1]])
    assert messages(report) == ["rule m has an invalid mostly 1.5; using 1"]


def test_only_required_and_count_look_at_empty_values():
    rules = [
        {"name": "type", "in": "stops", "column": "v", "type": "integer"},
        {"name": "range", "in": "stops", "column": "v", "range": [0, 1]},
        {"name": "one_of", "in": "stops", "column": "v", "one_of": ["a"]},
        {"name": "pattern", "in": "stops", "column": "v", "pattern": "^a$"},
        {"name": "length", "in": "stops", "column": "v", "length": {"min": 2}},
        {"name": "unique", "in": "stops", "column": "v", "unique": True},
        {"name": "exists", "in": "stops", "column": "v", "exists_in": {"in": "stops", "column": "v"}},
        {"name": "required", "in": "stops", "column": "v", "required": True},
        {"name": "count", "in": "stops", "count": {"min": 3}},
    ]
    report = run(rules, [["v", "other"], [" ", 1], ["x", 1]])
    assert {r["rule"]: r["checked"] for r in report["rules"]} == {
        "type": 1,
        "range": 1,
        "one_of": 1,
        "pattern": 1,
        "length": 1,
        "unique": 1,
        "exists": 1,
        "required": 2,
        "count": 1,
    }
    assert "found 2 rows, expected at least 3" in messages(report)


# rule configuration


def test_expands_the_columns_shorthand():
    report = run_in_memory(
        {
            "sources": {
                "stops": {
                    "file": "input.csv",
                    "columns": {
                        "lon": {"range": [-180, 180], "severity": "warning"},
                        "id": {"required": True, "unique": True},
                        "3": {"type": "integer"},
                    },
                }
            }
        },
        tables={"input.csv": [["id", "lon", "n"], ["a", 200, "x"], ["a", 1, "2"]]},
    )
    # integer-like keys come first, like the order of a JavaScript object
    assert [r["rule"] for r in report["rules"]] == [
        "stops.3.type",
        "stops.lon.range",
        "stops.id.required",
        "stops.id.unique",
    ]
    assert report["findings"][1]["rule"] == "stops.lon.range"
    assert report["findings"][1]["severity"] == "warning"


def test_a_missing_sheet_or_column_is_one_error_and_dependent_rules_are_skipped():
    report = run_in_memory(
        {
            "sources": {"stops": {"file": "in.xlsx", "sheet": "stops"}, "gone": {"file": "in.xlsx", "sheet": "gone"}},
            "rules": [
                {"name": "a", "in": "stops", "column": "lon", "range": [0, 1]},
                {"name": "b", "in": "stops", "column": "lon", "required": True},
                {"name": "c", "in": "gone", "column": "x", "required": True},
                {"name": "d", "in": "stops", "column": "id", "exists_in": {"in": "gone", "column": "x"}},
            ],
        },
        tables={"in.xlsx": {"stops": [["id"], ["a"]]}},
    )
    assert report["findings"] == [
        {
            "rule": "gone",
            "severity": "error",
            "message": 'sheet "gone" not found',
            "location": {"file": "in.xlsx", "sheet": "gone", "display": 'in.xlsx, sheet "gone"'},
        },
        {
            "rule": "stops",
            "severity": "error",
            "message": 'column "lon" not found',
            "location": {"file": "in.xlsx", "sheet": "stops", "display": 'in.xlsx, sheet "stops"'},
        },
    ]
    assert all(r["skipped"] for r in report["rules"])
    assert report["summary"]["errors"] == 2


def test_unknown_checks_and_keys_are_warnings_never_silent_passes():
    report = run_in_memory(
        {
            "enforce": "block",
            "colour": "red",
            "sources": SOURCES,
            "rules": [
                {"name": "x", "in": "stops", "column": "v", "is_prime": True},
                {"name": "y", "in": "stops", "column": "v", "range": [0, 1], "extra": 1},
                {"name": "z", "in": "stops", "column": "v", "range": [0, 1], "type": "integer"},
            ],
        },
        tables={"input.csv": [["v"], [5]]},
    )
    assert messages(report) == [
        "validation uses unsupported key colour",
        "rule x uses unsupported check is_prime",
        "rule y uses unsupported check extra",
        "rule z has more than one check (range, type)",
        "value 5 is out of range [0, 1]",
    ]
    rule_x = next(r for r in report["rules"] if r["rule"] == "x")
    assert rule_x["passed"] is False
    assert rule_x["skipped"] is True


def test_rule_names_missing_and_duplicate():
    report = run(
        [
            {"in": "stops", "column": "v", "range": [0, 1]},
            {"name": "a", "in": "stops", "column": "v", "range": [0, 1]},
            {"name": " a ", "in": "stops", "column": "v", "range": [0, 1]},
            "not a rule",
        ],
        [["v"], [0]],
    )
    assert messages(report) == [
        "rule 1 has no name",
        "rule name a is used more than once; this one is shown as a (2)",
        "rule 4 must be an object",
    ]
    assert [r["rule"] for r in report["rules"]] == ["rule 1", "a", "a (2)"]


def test_caps_findings_per_rule_at_max_findings_but_counts_every_failure():
    report = run([{"name": "r", "in": "stops", "column": "v", "range": [0, 1]}], [["v"], [5], [6], [7]], max_findings=2)
    assert report["rules"][0]["failed"] == 3
    assert report["rules"][0]["reported"] == 2
    assert report["rules"][0]["failed_percent"] == 100
    assert len(report["findings"]) == 2


def test_failed_percent_is_rounded_to_two_decimals():
    report = run([{"name": "r", "in": "stops", "column": "v", "range": [0, 1]}], [["v"], [5], [0], [1]])
    assert report["rules"][0]["failed_percent"] == 33.33


def test_fills_message_templates():
    report = run(
        [
            {
                "name": "r",
                "in": "stops",
                "column": "lon",
                "range": [-180, 180],
                "message": "{column} {value} not in {min}..{max} ({rule}, {unknown}, {path})",
            }
        ],
        [["lon"], [190]],
    )
    assert messages(report) == ["lon 190 not in -180..180 (r, {unknown}, {path})"]


def test_message_templates_with_check_arguments():
    report = run(
        [
            {"name": "a", "in": "stops", "column": "v", "one_of": ["x", 2], "message": "{value} not in {allowed}"},
            {"name": "b", "in": "stops", "column": "v", "length": {"max": 1}, "message": "{length} > {max}"},
        ],
        [["v"], ["abc"]],
    )
    assert messages(report) == ["abc not in x, 2", "3 > 1"]


def test_uses_a_default_warn_enforce_and_handles_a_non_object_config():
    assert run_in_memory(None)["findings"] == []
    assert run_in_memory("nope")["findings"][0]["message"] == "the validation rules must be an object"


def test_invalid_top_level_values_are_warnings():
    report = run_in_memory({"enforce": "maybe", "max_findings": -1, "sources": [], "rules": {}})
    assert messages(report) == [
        'validation uses unsupported enforce "maybe"; using warn',
        "validation has an invalid max_findings -1 (it must be a positive whole number); using 100",
        '"sources" must be an object',
        '"rules" must be a list',
    ]
