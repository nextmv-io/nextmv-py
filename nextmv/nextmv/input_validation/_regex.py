"""
Regular expressions for the `pattern` check.

Patterns use JavaScript regular expression syntax (without flags). v1
patterns may not use lookaround or backreferences, so that other engines (for
example RE2) accept the same patterns. Accepted patterns are translated to
Python `re` syntax with the same meaning: `$` only matches at the very end,
`.` does not match line terminators, `\\d` and `\\w` are ASCII-only, `\\s`
matches JavaScript whitespace, and matching works on UTF-16 code units.
"""

import re
import warnings

_WS_CLASS = "\\t\\n\\x0b\\x0c\\r \\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff"
_HEX2 = re.compile(r"[0-9A-Fa-f]{2}")
_HEX4 = re.compile(r"[0-9A-Fa-f]{4}")
_QUANTIFIER = re.compile(r"\{[0-9]+(,[0-9]*)?\}")
_GROUP_NAME = re.compile(r"\(\?<([A-Za-z_$][A-Za-z0-9_$]*)>")
_OCTAL = re.compile(r"[0-3][0-7]{0,2}|[4-7][0-7]?")
_DIGITS = re.compile(r"[0-9]+")
_NAMED_REFERENCE = re.compile(r"k<([A-Za-z_$][A-Za-z0-9_$]*)>")
_LOOKAROUNDS = ("(?=", "(?!", "(?<=", "(?<!")


def to_code_units(text: str) -> str:
    """
    The text with characters outside the BMP written as surrogate pairs.

    JavaScript patterns without the `u` flag work on UTF-16 code units, so
    both the pattern and the text are matched in this form.
    """

    if text.isascii() or all(ord(char) <= 0xFFFF for char in text):
        return text
    units = []
    for char in text:
        code = ord(char)
        if code > 0xFFFF:
            code -= 0x10000
            units.append(chr(0xD800 + (code >> 10)))
            units.append(chr(0xDC00 + (code & 0x3FF)))
        else:
            units.append(char)
    return "".join(units)


class RegexSyntaxError(Exception):
    """The pattern is not a valid regular expression."""


def get_regex_unsupported_reason(pattern: str) -> str | None:  # noqa: C901
    """Returns what makes the pattern unsupported, or None when it is fine."""

    in_class = False
    i = 0
    n = len(pattern)
    while i < n:
        char = pattern[i]
        if char == "\\":
            following = pattern[i + 1] if i + 1 < n else None
            if not in_class and following is not None:
                if following in "123456789":
                    return "a backreference"
                if following == "k" and pattern[i + 2 : i + 3] == "<":
                    return "a backreference"
            i += 2
            continue
        if in_class:
            if char == "]":
                in_class = False
            i += 1
            continue
        if char == "[":
            in_class = True
            # a "]" straight after "[" or "[^" is a literal
            if pattern[i + 1 : i + 2] == "^":
                i += 1
            if pattern[i + 1 : i + 2] == "]":
                i += 1
            i += 1
            continue
        if char == "(" and pattern[i + 1 : i + 2] == "?":
            rest = pattern[i + 2 : i + 4]
            if rest.startswith("=") or rest.startswith("!"):
                return "a lookahead"
            if rest in ("<=", "<!"):
                return "a lookbehind"
        i += 1
    return None


def _group_names(pattern: str) -> list[str | None]:  # noqa: C901
    """The capturing groups in order: the name of a named group, else None."""

    names: list[str | None] = []
    in_class = False
    i = 0
    while i < len(pattern):
        char = pattern[i]
        if char == "\\":
            i += 2
            continue
        if in_class:
            in_class = char != "]"
        elif char == "[":
            if pattern.startswith("[]", i):
                i += 2
                continue
            if pattern.startswith("[^]", i):
                i += 3
                continue
            in_class = True
            if pattern[i + 1 : i + 2] == "^":
                i += 1
        elif char == "(":
            named = _GROUP_NAME.match(pattern, i)
            if named:
                names.append(named.group(1))
            elif pattern[i + 1 : i + 2] != "?":
                names.append(None)
        i += 1
    return names


class _Translator:
    """Translates a JavaScript pattern (without flags) to Python `re` syntax."""

    def __init__(self, pattern: str):
        self.pattern = pattern
        self.names = _group_names(pattern)
        self.has_named = any(name is not None for name in self.names)
        # group numbers of the open groups (0 for groups that do not capture)
        self.open: list[int] = []
        self.closed: set[int] = set()
        self.next_group = 1

    def backreference(self, group: int) -> str:
        # a group that has not closed yet, or did not take part, matches empty
        if group not in self.closed:
            return "(?:)"
        return f"(?({group})\\{group})"

    def decimal_escape(self, start: int, in_class: bool) -> tuple[str, int]:
        """
        A backslash followed by a digit 1-9 at `start`: a backreference when
        the group exists, otherwise a legacy octal escape ("8" and "9" are
        literals).
        """

        digits = _DIGITS.match(self.pattern, start).group()
        if not in_class and int(digits) <= len(self.names):
            return self.backreference(int(digits)), start + len(digits)
        if digits[0] in "89":
            return digits[0], start + 1
        octal = _OCTAL.match(self.pattern, start).group()
        return f"\\x{int(octal, 8):02x}", start + len(octal)

    def escape(self, i: int, in_class: bool) -> tuple[str, int]:  # noqa: C901
        """Translates the escape at `pattern[i]` (a backslash); returns (text, next index)."""

        pattern = self.pattern
        if i + 1 >= len(pattern):
            raise RegexSyntaxError("\\ at end of pattern")
        char = pattern[i + 1]
        following = i + 2
        if char in "dDwW":
            return "\\" + char, following
        if char == "s":
            return (_WS_CLASS if in_class else f"[{_WS_CLASS}]"), following
        if char == "S":
            return ("\\S" if in_class else f"[^{_WS_CLASS}]"), following
        if char in "bB":
            if in_class:
                return ("\\x08" if char == "b" else "B"), following
            return "\\" + char, following
        if char in "nrtvf":
            return "\\" + char, following
        if char == "0":
            return "\\0", following
        if char in "123456789":
            return self.decimal_escape(i + 1, in_class)
        if char == "k" and self.has_named:
            # with named groups, "\k" must be a named backreference
            reference = _NAMED_REFERENCE.match(pattern, i + 1)
            if not reference or reference.group(1) not in self.names:
                raise RegexSyntaxError("invalid named reference")
            if in_class:
                return "k", following
            return self.backreference(self.names.index(reference.group(1)) + 1), reference.end()
        if char == "c":
            letter = pattern[following : following + 1]
            if letter.isascii() and letter.isalpha():
                return f"\\x{ord(letter) % 32:02x}", following + 1
            return "\\\\c", following
        if char == "x":
            if _HEX2.fullmatch(pattern[following : following + 2]):
                return "\\x" + pattern[following : following + 2], following + 2
            return "x", following
        if char == "u":
            if _HEX4.fullmatch(pattern[following : following + 4]):
                return "\\u" + pattern[following : following + 4], following + 4
            return "u", following
        if char.isascii() and char.isalpha():
            # an identity escape of a letter without meaning, e.g. "\e" is "e"
            return char, following
        return re.escape(char), following

    def group(self, i: int) -> tuple[str, int]:
        """Translates the group start at `pattern[i]`; returns (text, next index)."""

        pattern = self.pattern
        if not pattern.startswith("(?", i):
            self.open.append(self.next_group)
            self.next_group += 1
            return "(", i + 1
        if pattern.startswith("(?:", i):
            self.open.append(0)
            return "(?:", i + 3
        for prefix in _LOOKAROUNDS:
            # only reached after "[]" or "[^]", which the safety check reads as the start of a class
            if pattern.startswith(prefix, i):
                self.open.append(0)
                return prefix, i + len(prefix)
        named = _GROUP_NAME.match(pattern, i)
        if named:
            self.open.append(self.next_group)
            self.next_group += 1
            return "(", named.end()
        raise RegexSyntaxError("invalid group")

    def translate(self) -> str:  # noqa: C901
        pattern = self.pattern
        out: list[str] = []
        i = 0
        n = len(pattern)
        in_class = False
        while i < n:
            char = pattern[i]
            if char == "\\":
                text, i = self.escape(i, in_class)
                out.append(text)
                continue
            if in_class:
                if char == "]":
                    in_class = False
                out.append(char)
                i += 1
                continue
            if char == "[":
                if pattern.startswith("[]", i):
                    # an empty class matches nothing
                    out.append("(?!)")
                    i += 2
                    continue
                if pattern.startswith("[^]", i):
                    # a negated empty class matches anything
                    out.append("[\\s\\S]")
                    i += 3
                    continue
                in_class = True
                out.append("[")
                i += 1
                if pattern[i : i + 1] == "^":
                    out.append("^")
                    i += 1
                continue
            if char == "(":
                text, i = self.group(i)
                out.append(text)
                continue
            if char == ")":
                if not self.open:
                    raise RegexSyntaxError("unmatched )")
                group = self.open.pop()
                if group:
                    self.closed.add(group)
                out.append(")")
                i += 1
                continue
            if char == "$":
                out.append("\\Z")
                i += 1
                continue
            if char == ".":
                out.append("[^\\n\\r\\u2028\\u2029]")
                i += 1
                continue
            if char == "{":
                quantifier = _QUANTIFIER.match(pattern, i)
                if not quantifier:
                    out.append("\\{")
                    i += 1
                    continue
                out.append(quantifier.group())
                i = quantifier.end()
            elif char in "*+?":
                out.append(char)
                i += 1
            else:
                out.append(char)
                i += 1
                continue
            # after a quantifier: an optional lazy "?", and no possessive "+"
            if pattern[i : i + 1] == "?":
                out.append("?")
                i += 1
            if pattern[i : i + 1] in ("+", "*", "{") and (pattern[i : i + 1] != "{" or _QUANTIFIER.match(pattern, i)):
                raise RegexSyntaxError("nothing to repeat")
        if in_class:
            raise RegexSyntaxError("unterminated character class")
        return "".join(out)


def compile_pattern(pattern: str) -> re.Pattern:
    """
    Compiles a JavaScript pattern; raises RegexSyntaxError if it is invalid.

    Match the compiled pattern against `to_code_units(text)`.
    """

    translated = _Translator(to_code_units(pattern)).translate()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return re.compile(translated, re.ASCII)
    except (re.error, OverflowError, RecursionError) as error:
        raise RegexSyntaxError(str(error)) from None
