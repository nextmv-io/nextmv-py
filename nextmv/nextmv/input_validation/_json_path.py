"""
A small JSONPath subset without `$`: `.key`, `["key with space"]`, `[n]` and
`[*]`. A path may also start with a bare key (`stops[*].id`), which is read as
`.stops[*].id`. An empty path (or `.`) selects the element itself.
"""

import json
import re
from dataclasses import dataclass
from typing import Any

from nextmv.input_validation._js import UNDEFINED, stringify, trim

_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$-]*")
_INDEX = re.compile(r"[0-9]+")

# A segment is ("key", name), ("index", n) or ("wildcard", None).
PathSegment = tuple[str, Any]


class PathSyntaxError(Exception):
    """A path that is not part of the supported subset."""


@dataclass
class PathMatch:
    """A value selected by a path, with its concrete location."""

    value: Any
    path: str


def _find_closing_bracket(text: str, start: int) -> int:
    quote = None
    i = start + 1
    while i < len(text):
        char = text[i]
        if quote:
            if char == "\\":
                i += 1
            elif char == quote:
                quote = None
        elif char in ('"', "'"):
            quote = char
        elif char == "]":
            return i
        i += 1
    return -1


def parse_path(source: str) -> list[PathSegment]:  # noqa: C901
    """Parses a path into segments; raises PathSyntaxError."""

    text = trim(source)
    segments: list[PathSegment] = []
    i = 0

    def read_key() -> None:
        nonlocal i
        start = i
        while i < len(text) and text[i] != "." and text[i] != "[":
            i += 1
        key = text[start:i]
        if not key:
            raise PathSyntaxError(f'empty key in path "{source}"')
        segments.append(("key", key))

    if text in ("", "."):
        return segments

    if text[0] not in ".[":
        read_key()

    while i < len(text):
        char = text[i]
        if char == ".":
            i += 1
            read_key()
            continue
        if char == "[":
            close = _find_closing_bracket(text, i)
            if close == -1:
                raise PathSyntaxError(f'unclosed "[" in path "{source}"')
            inner = trim(text[i + 1 : close])
            i = close + 1
            if inner == "*":
                segments.append(("wildcard", None))
            elif _INDEX.fullmatch(inner):
                segments.append(("index", int(inner)))
            elif len(inner) >= 1 and (
                (inner.startswith('"') and inner.endswith('"')) or (inner.startswith("'") and inner.endswith("'"))
            ):
                quoted = '"' + inner[1:-1].replace('"', '\\"') + '"' if inner[0] == "'" else inner
                try:
                    key = json.loads(quoted)
                except ValueError:
                    raise PathSyntaxError(f'invalid quoted key in path "{source}"') from None
                if not isinstance(key, str):
                    raise PathSyntaxError(f'invalid quoted key in path "{source}"')
                segments.append(("key", key))
            else:
                raise PathSyntaxError(f'unsupported "[{inner}]" in path "{source}"')
            continue
        raise PathSyntaxError(f'unexpected "{char}" in path "{source}"')

    return segments


def format_key_segment(key: str) -> str:
    return f".{key}" if _IDENTIFIER.fullmatch(key) else f"[{stringify(key)}]"


def format_path(path: list[PathSegment]) -> str:
    if not path:
        return "."
    parts = []
    for kind, arg in path:
        if kind == "key":
            parts.append(format_key_segment(arg))
        elif kind == "index":
            parts.append(f"[{arg}]")
        else:
            parts.append("[*]")
    return "".join(parts)


def evaluate_path(root: Any, path: list[PathSegment], base_path: str = "") -> list[PathMatch]:
    """
    Evaluates a path. A missing key or index yields one match with an
    undefined value (so `required` can report it), except below a `[*]` that
    has nothing to expand: an absent or empty array yields no matches.
    """

    current = [PathMatch(root, base_path)]
    for kind, arg in path:
        following: list[PathMatch] = []
        for match in current:
            value = match.value
            if kind == "wildcard":
                if isinstance(value, list):
                    for index, item in enumerate(value):
                        following.append(PathMatch(item, f"{match.path}[{index}]"))
                continue
            if kind == "index":
                item = value[arg] if isinstance(value, list) and arg < len(value) else UNDEFINED
                following.append(PathMatch(item, f"{match.path}[{arg}]"))
                continue
            item = value.get(arg, UNDEFINED) if isinstance(value, dict) else UNDEFINED
            following.append(PathMatch(item, f"{match.path}{format_key_segment(arg)}"))
        current = following
    return [PathMatch(match.value, match.path or ".") for match in current]


def get_at_path(root: Any, path: list[PathSegment]) -> Any:
    """The single value at a relative path (no wildcards expected)."""

    matches = evaluate_path(root, path)
    return matches[0].value if len(matches) == 1 else UNDEFINED
