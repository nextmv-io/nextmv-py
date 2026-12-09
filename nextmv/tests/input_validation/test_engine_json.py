"""Checks on JSON documents, and the JSON path subset."""

import pytest
from nextmv.input_validation import describe_rules
from nextmv.input_validation._in_memory import run_in_memory
from nextmv.input_validation._json_path import PathSyntaxError, evaluate_path, parse_path
from nextmv.input_validation._location import get_column_letter

DOCUMENT = {
    "stops": [
        {"id": "s1", "location": {"lon": 10, "lat": 1}, "vehicle": "v1", "start": 1, "end": 2},
        {"id": "s2", "location": {"lon": 200}, "vehicle": "v9", "start": 5, "end": 2},
        {"id": "s1", "location": {}, "tags": []},
    ],
    "vehicles": [{"id": "v1"}],
    "key with space": [1],
}


def run(rules, **extra):
    return run_in_memory({"rules": rules, **extra}, document=DOCUMENT)


def test_parses_keys_quoted_keys_indices_and_wildcards():
    assert parse_path('.a["b c"][0][*].d') == [
        ("key", "a"),
        ("key", "b c"),
        ("index", 0),
        ("wildcard", None),
        ("key", "d"),
    ]
    assert parse_path("stops[*]") == [("key", "stops"), ("wildcard", None)]
    assert parse_path("['it''s']") == [("key", "it''s")]
    with pytest.raises(PathSyntaxError):
        parse_path(".a[?(@.x)]")


def test_returns_concrete_paths():
    assert [m.path for m in evaluate_path(DOCUMENT, parse_path(".stops[*].location.lon"))] == [
        ".stops[0].location.lon",
        ".stops[1].location.lon",
        ".stops[2].location.lon",
    ]
    matches = evaluate_path(DOCUMENT, parse_path('["key with space"][0]'))
    assert [(m.value, m.path) for m in matches] == [(1, '["key with space"][0]')]


def test_range_skips_missing_values():
    report = run([{"name": "lon", "path": ".stops[*].location.lon", "range": [-180, 180]}])
    assert report["findings"] == [
        {
            "rule": "lon",
            "severity": "error",
            "message": "value 200 is out of range [-180, 180]",
            "value": 200,
            "location": {"file": "input", "path": ".stops[1].location.lon", "display": "input, .stops[1].location.lon"},
        }
    ]


def test_required_with_a_list_checks_keys_on_each_selected_object():
    report = run([{"name": "r", "path": ".stops[*]", "required": [".location.lon", ".vehicle"]}])
    assert [f["location"]["path"] for f in report["findings"]] == [".stops[2].location.lon", ".stops[2].vehicle"]
    assert report["findings"][0]["message"] == ".location.lon is missing"


def test_required_treats_empty_arrays_and_objects_as_missing():
    report = run([{"name": "r", "path": ".stops[*].tags", "required": True}])
    assert [f["location"]["path"] for f in report["findings"]] == [
        ".stops[0].tags",
        ".stops[1].tags",
        ".stops[2].tags",
    ]


def test_type_with_strict_type_disables_conversion():
    report = run_in_memory(
        {"rules": [{"name": "s", "path": ".v[*]", "type": "integer", "strict_type": True}]},
        document={"v": [1, "2", 3.5]},
    )
    assert [f["value"] for f in report["findings"]] == ["2", 3.5]


def test_length_counts_json_array_items():
    report = run([{"name": "l", "path": ".stops[*].tags", "length": {"min": 1}}])
    assert report["rules"][0]["checked"] == 1
    assert report["rules"][0]["failed"] == 1


def test_unique_exists_in_compare_and_where_use_relative_paths():
    report = run(
        [
            {"name": "u", "path": ".stops[*].id", "unique": True},
            {"name": "e", "path": ".stops[*].vehicle", "exists_in": {"path": ".vehicles[*].id"}},
            {"name": "c", "path": ".stops[*]", "compare": {"left": ".start", "op": "<=", "right": ".end"}},
            {"name": "w", "path": ".stops[*]", "where": {"path": ".id", "equals": "s1"}, "required": [".location.lon"]},
        ]
    )
    assert [[f["rule"], f["message"]] for f in report["findings"]] == [
        ["u", 'value "s1" is a duplicate (first seen at .stops[0].id)'],
        ["e", 'value "v9" is not found in .vehicles[*].id'],
        ["c", ".start 5 is not <= .end 2"],
        ["w", ".location.lon is missing"],
    ]


def test_count_on_an_empty_selection_is_0():
    report = run(
        [
            {"name": "c", "path": ".missing[*]", "count": {"min": 1}},
            {"name": "ok", "path": ".vehicles[*]", "count": {"min": 1, "max": 1}},
        ]
    )
    assert [f["message"] for f in report["findings"]] == ["found 0 elements, expected at least 1"]


def test_reads_a_named_json_file_in_a_multi_file_input():
    report = run_in_memory(
        {
            "rules": [
                {"name": "lon", "in": {"file": "data.json"}, "path": ".stops[*].location.lon", "range": [-180, 180]},
                {"name": "gone", "in": {"file": "other.json"}, "path": ".x", "required": True},
            ]
        },
        json={"data.json": DOCUMENT},
    )
    assert [f["location"]["display"] for f in report["findings"]] == [
        "other.json",
        "data.json, .stops[1].location.lon",
    ]


def test_object_values_are_written_as_json():
    report = run_in_memory(
        {"rules": [{"name": "t", "path": ".v[*]", "type": "number"}]},
        document={"v": [{"b": 1, "2": None, "a": [1.5, True]}, [1, "x"]]},
    )
    assert [f["message"] for f in report["findings"]] == [
        'value {"2":null,"b":1,"a":[1.5,true]} is not a number',
        'value [1,"x"] is not a number',
    ]


def test_long_values_are_shortened_in_messages():
    report = run_in_memory(
        {"rules": [{"name": "t", "path": ".v", "type": "number"}]},
        document={"v": list(range(40))},
    )
    message = report["findings"][0]["message"]
    assert message.startswith("value [0,1,2,")
    assert message.endswith("... is not a number")
    assert len(message) == len("value ") + 80 + len(" is not a number")


def test_describes_rules_with_description_overriding_the_sentence():
    sentences = describe_rules(
        {
            "sources": {"stops": {"file": "input.xlsx", "sheet": "stops"}},
            "rules": [
                {"name": "a", "in": "stops", "column": "lon", "range": [-180, 180]},
                {
                    "name": "b",
                    "in": "stops",
                    "column": "kind",
                    "one_of": ["pickup", "delivery"],
                    "where": {"column": "x", "not_empty": True},
                    "mostly": 0.99,
                },
                {"name": "c", "path": ".stops[*]", "count": {"min": 1}},
                {"name": "d", "description": "Every stop has an id", "path": ".id", "required": True},
                {"name": "e", "in": "stops", "compare": {"left": "a", "op": "<", "right": 2}},
            ],
        }
    )
    assert [d["sentence"] for d in sentences] == [
        "stops › lon must be between -180 and 180",
        "stops › kind must be one of pickup, delivery where x is not empty (for at least 99% of values)",
        ".stops[*] must have at least 1 elements",
        "Every stop has an id",
        "stops must have a < column 2",
    ]


def test_writes_excel_column_letters():
    assert [get_column_letter(n) for n in [1, 4, 26, 27, 52, 703]] == ["A", "D", "Z", "AA", "AZ", "AAA"]
