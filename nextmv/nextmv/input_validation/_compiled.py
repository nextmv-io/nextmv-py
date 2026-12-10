"""The compiled form of the validation rules."""

import re
from dataclasses import dataclass, field
from typing import Any

from nextmv.input_validation._dates import UTC, Zone
from nextmv.input_validation._json_path import PathSegment

# A column is a header name or a 1-based position.
ColumnRef = int | str


@dataclass(eq=False)
class TableSource:
    """A table: a CSV file or a sheet of an XLSX file."""

    # unique per distinct (file, sheet, header_row, delimiter, timezone)
    key: tuple
    # shown in sentences and findings: the source name, or the file (and sheet)
    label: str
    file: str
    sheet: str | None
    header_row: int
    # the field delimiter of a CSV file; None for XLSX sheets
    delimiter: str | None = None
    # local dates and times are read in this zone
    zone: Zone = UTC


@dataclass
class JsonSource:
    """A JSON document; `file` None is the input's single JSON document."""

    file: str | None = None
    # local dates and times are read in this zone
    zone: Zone = UTC


@dataclass
class ColumnField:
    column: ColumnRef
    kind: str = "column"


@dataclass
class PathField:
    path: list[PathSegment]
    text: str
    kind: str = "path"


FieldRef = ColumnField | PathField


@dataclass
class WhereCondition:
    """
    A `where` condition. `kind` is "all", "any", "not", "compare" or "empty".
    """

    kind: str
    conditions: list["WhereCondition"] = field(default_factory=list)
    condition: "WhereCondition | None" = None
    field: FieldRef | None = None
    op: str = ""
    value: Any = None
    empty: bool = False


@dataclass
class ExistsInRef:
    """The values `exists_in` looks up: a table column or a JSON path."""

    kind: str
    source: Any
    column: ColumnRef | None = None
    path: list[PathSegment] | None = None
    text: str = ""


@dataclass
class Check:
    """One check; which attributes are used depends on `kind`."""

    kind: str
    keys: list[FieldRef] | None = None
    type: str = ""
    strict: bool = False
    min: Any = None
    max: Any = None
    exclusive_min: bool = False
    exclusive_max: bool = False
    allowed: list[Any] = field(default_factory=list)
    case_insensitive: bool = False
    pattern: str = ""
    regex: re.Pattern | None = None
    by: list[FieldRef] | None = None
    ref: ExistsInRef | None = None
    left: FieldRef | None = None
    op: str = ""
    right: FieldRef | None = None


@dataclass
class RuleTarget:
    """What a rule checks: table columns, or the elements a JSON path selects."""

    kind: str
    source: Any
    columns: list[ColumnRef] = field(default_factory=list)
    path: list[PathSegment] = field(default_factory=list)
    text: str = ""


@dataclass(eq=False)
class CompiledRule:
    index: int
    name: str
    description: str | None
    severity: str
    message: str | None
    mostly: float
    where: WhereCondition | None
    target: RuleTarget
    check: Check
    # the raw check argument, for message templates
    args: dict[str, Any]


@dataclass
class SkippedRule:
    index: int
    name: str
    reason: str


@dataclass
class CompiledValidation:
    enforce: str
    max_findings: int
    rules: list[CompiledRule]
    # findings about the configuration itself (unsupported checks or keys)
    config_findings: list[dict[str, Any]]
    # rules that were dropped, with the reason
    skipped_rules: list[SkippedRule]
