"""
Regular expressions for the `pattern` check.

Patterns use one portable subset of regular expression syntax, so that every
implementation (and engines such as RE2) accepts the same patterns with the
same meaning:

- literals, `.`, `^`, `$`, `|`, groups `(...)` and `(?:...)`;
- non-empty classes `[...]` and `[^...]` with ranges and class escapes (a
  `[` inside a class must be escaped);
- the escapes `\\d \\D \\w \\W \\s \\S \\t \\n \\r` and escaped syntax
  characters `\\^ \\$ \\\\ \\. \\* \\+ \\? \\( \\) \\[ \\] \\{ \\} \\| \\/ \\-`;
- the quantifiers `* + ? {n} {n,} {n,m}`, each optionally lazy (`?`).

Anything else is rejected with a message that names what was found. Patterns
match Unicode code points; `\\d` is `[0-9]`, `\\w` is `[A-Za-z0-9_]`, `\\s`
is the JavaScript whitespace set, `.` matches any code point except line
terminators, `$` matches only at the very end, and a pattern matches anywhere
in the value unless it is anchored.
"""

import re
import warnings

MAX_PATTERN_LENGTH = 256

# JavaScript's WhiteSpace and LineTerminator characters (`\s`)
_WS = "\\t\\n\\x0b\\x0c\\r \\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff"
_DOT = "[^\\n\\r\\u2028\\u2029]"
_SYNTAX_CHARACTERS = "^$\\.*+?()[]{}|/-"
_CLASS_ESCAPES = "dDwWsS"
_CONTROL_ESCAPES = {"t": "\\t", "n": "\\n", "r": "\\r"}
_QUANTIFIER = re.compile(r"\{([0-9]+)(,([0-9]*))?\}")
_EMPTY_MIN_QUANTIFIER = re.compile(r"\{,[0-9]*\}")
_INLINE_FLAGS = re.compile(r"\(\?[A-Za-z-]+[:)]")


class PatternError(ValueError):
    """The pattern is not supported; the message completes `"pattern" ...`."""


def _unsupported(what: str) -> PatternError:
    return PatternError(f"uses {what}, which is not supported")


def _invalid(reason: str) -> PatternError:
    return PatternError(f"is not a valid regular expression: {reason}")


def _escape_name(pattern: str, i: int) -> str:
    """The escape at `pattern[i]` (a backslash) as written, for messages."""

    following = pattern[i + 1]
    if following in "pP" and pattern[i + 2 : i + 3] == "{":
        end = pattern.find("}", i)
        return pattern[i : end + 1] if end != -1 else pattern[i : i + 3]
    if following == "x":
        return pattern[i : i + 4]
    if following == "u":
        if pattern[i + 2 : i + 3] == "{":
            end = pattern.find("}", i)
            return pattern[i : end + 1] if end != -1 else pattern[i : i + 3]
        return pattern[i : i + 6]
    if following == "k" and pattern[i + 2 : i + 3] == "<":
        end = pattern.find(">", i)
        return pattern[i : end + 1] if end != -1 else pattern[i : i + 3]
    if following.isdigit():
        digits = re.match(r"[0-9]+", pattern[i + 1 :]).group()
        return "\\" + digits
    return pattern[i : i + 2]


def _rejected_escape(pattern: str, i: int) -> PatternError:
    name = _escape_name(pattern, i)
    following = pattern[i + 1]
    if following in "123456789" or following == "k":
        return _unsupported(f'a backreference "{name}"')
    if following in "bB":
        return _unsupported(f'a word boundary "{name}"')
    if following in "pP":
        return _unsupported(f'a Unicode property escape "{name}"')
    return _unsupported(f'the escape "{name}"')


class _Translator:
    """Checks a pattern against the subset and writes it in Python `re` syntax."""

    def __init__(self, pattern: str):
        self.pattern = pattern
        self.i = 0
        self.depth = 0

    def translate(self) -> str:
        out = self.alternatives()
        if self.i < len(self.pattern):
            # only a ")" stops the top level early
            raise _invalid('unmatched ")"')
        return out

    def alternatives(self) -> str:
        parts = [self.sequence()]
        while self.peek() == "|":
            self.i += 1
            parts.append(self.sequence())
        return "|".join(parts)

    def peek(self, length: int = 1) -> str:
        return self.pattern[self.i : self.i + length]

    def sequence(self) -> str:  # noqa: C901
        pattern = self.pattern
        out: list[str] = []
        while self.i < len(pattern):
            char = pattern[self.i]
            if char == "|":
                break
            if char == ")":
                if self.depth == 0:
                    raise _invalid('unmatched ")"')
                break
            if char in "^$":
                self.i += 1
                out.append("^" if char == "^" else "\\Z")
                if self.peek() and self._quantifier_text() is not None:
                    raise _unsupported(f'a quantifier without anything to repeat "{self._quantifier_text()}"')
                continue
            if char in "*+?":
                raise _unsupported(f'a quantifier without anything to repeat "{char}"')
            if char == "{":
                quantifier = self._quantifier_text()
                if quantifier is not None:
                    raise _unsupported(f'a quantifier without anything to repeat "{quantifier}"')
            atom = self.atom()
            out.append(atom + self.quantifier())
        return "".join(out)

    def _quantifier_text(self) -> str | None:
        """The quantifier at the current position as written, or None."""

        char = self.peek()
        if char in ("*", "+", "?"):
            return char
        if char == "{":
            match = _QUANTIFIER.match(self.pattern, self.i)
            if match:
                return match.group()
        return None

    def quantifier(self) -> str:
        pattern = self.pattern
        char = self.peek()
        if char in ("*", "+", "?"):
            text = char
            self.i += 1
        elif char == "{":
            if _EMPTY_MIN_QUANTIFIER.match(pattern, self.i):
                raise _unsupported(f'the quantifier "{_EMPTY_MIN_QUANTIFIER.match(pattern, self.i).group()}"')
            match = _QUANTIFIER.match(pattern, self.i)
            if not match:
                raise _unsupported('an unescaped "{"')
            if match.group(3) and int(match.group(3)) < int(match.group(1)):
                raise _invalid(f'numbers out of order in "{match.group()}"')
            text = match.group()
            self.i = match.end()
        else:
            return ""
        if self.peek() == "?":
            text += "?"
            self.i += 1
        following = self.peek()
        if following == "+":
            raise _unsupported(f'a possessive quantifier "{text}+"')
        if following in ("*", "?") or (following == "{" and _QUANTIFIER.match(pattern, self.i)):
            raise _unsupported(f'a quantifier without anything to repeat "{self._quantifier_text()}"')
        return text

    def atom(self) -> str:
        pattern = self.pattern
        char = pattern[self.i]
        if char == ".":
            self.i += 1
            return _DOT
        if char == "(":
            return self.group()
        if char == "[":
            return self.character_class()
        if char == "\\":
            return self.escape()
        if char == "{" and _EMPTY_MIN_QUANTIFIER.match(pattern, self.i):
            raise _unsupported(f'the quantifier "{_EMPTY_MIN_QUANTIFIER.match(pattern, self.i).group()}"')
        if char in "]}{":
            raise _unsupported(f'an unescaped "{char}"')
        self.i += 1
        return re.escape(char)

    def group(self) -> str:
        pattern = self.pattern
        start = self.i
        if pattern.startswith("(?", start):
            if pattern.startswith("(?:", start):
                self.i += 3
                prefix = "(?:"
            elif pattern.startswith("(?=", start) or pattern.startswith("(?!", start):
                raise _unsupported(f'a lookahead "{pattern[start : start + 3]}"')
            elif pattern.startswith("(?<=", start) or pattern.startswith("(?<!", start):
                raise _unsupported(f'a lookbehind "{pattern[start : start + 4]}"')
            elif pattern.startswith("(?<", start) or pattern.startswith("(?P", start):
                end = pattern.find(">", start)
                raise _unsupported(f'a named group "{pattern[start : end + 1] if end != -1 else pattern[start:]}"')
            else:
                flags = _INLINE_FLAGS.match(pattern, start)
                if flags:
                    raise _unsupported(f'an inline flag "{flags.group()}"')
                raise _unsupported(f'the group syntax "{pattern[start : start + 3]}"')
        else:
            self.i += 1
            prefix = "("
        self.depth += 1
        inner = self.alternatives()
        self.depth -= 1
        if self.peek() != ")":
            raise _invalid('missing ")"')
        self.i += 1
        return f"{prefix}{inner})"

    def escape(self) -> str:
        pattern = self.pattern
        if self.i + 1 >= len(pattern):
            raise _invalid('"\\" at the end')
        char = pattern[self.i + 1]
        if char in _CLASS_ESCAPES:
            self.i += 2
            if char == "s":
                return f"[{_WS}]"
            if char == "S":
                return f"[^{_WS}]"
            return "\\" + char
        if char in _CONTROL_ESCAPES:
            self.i += 2
            return _CONTROL_ESCAPES[char]
        if char in _SYNTAX_CHARACTERS:
            self.i += 2
            return re.escape(char)
        raise _rejected_escape(pattern, self.i)

    def _class_item(self) -> tuple[str, str | None]:
        """One class item: ("char", the character) or ("escape", the class escape letter)."""

        pattern = self.pattern
        char = pattern[self.i]
        if char == "[":
            # keeps "[[:alpha:]]" and nested class syntax out of the subset
            raise PatternError('uses an unescaped "[" inside a class, which is not supported; write \\[')
        if char != "\\":
            self.i += 1
            return "char", char
        if self.i + 1 >= len(pattern):
            raise _invalid('"\\" at the end')
        following = pattern[self.i + 1]
        if following in _CLASS_ESCAPES:
            self.i += 2
            return "escape", following
        if following in _CONTROL_ESCAPES:
            self.i += 2
            return "char", {"t": "\t", "n": "\n", "r": "\r"}[following]
        if following in _SYNTAX_CHARACTERS:
            self.i += 2
            return "char", following
        raise _rejected_escape(pattern, self.i)

    def character_class(self) -> str:  # noqa: C901
        pattern = self.pattern
        start = self.i
        self.i += 1
        negated = self.peek() == "^"
        if negated:
            self.i += 1
        if self.peek() == "]":
            raise _unsupported(f'an empty class "{pattern[start : self.i + 1]}"')
        parts: list[str] = []
        not_space = False
        while True:
            if self.i >= len(pattern):
                raise _invalid('missing "]"')
            if pattern[self.i] == "]":
                self.i += 1
                break
            item_start = self.i
            kind, value = self._class_item()
            is_range = self.peek() == "-" and self.i + 1 < len(pattern) and pattern[self.i + 1] != "]"
            if is_range:
                self.i += 1
                end_kind, end_value = self._class_item()
                if kind == "escape" or end_kind == "escape":
                    escape = value if kind == "escape" else end_value
                    raise _invalid(f'a range cannot use "\\{escape}"')
                if ord(end_value) < ord(value):
                    raise _invalid(f'range out of order in "{pattern[item_start : self.i]}"')
                parts.append(f"{_class_char(value)}-{_class_char(end_value)}")
            elif kind == "escape":
                if value == "s":
                    parts.append(_WS)
                elif value == "S":
                    not_space = True
                else:
                    parts.append("\\" + value)
            else:
                parts.append(_class_char(value))
        items = "".join(parts)
        if not not_space:
            return f"[{'^' if negated else ''}{items}]"
        # "\S" in a class: Python's ASCII "\S" differs from JavaScript's, so
        # write the class as an alternative with the JavaScript set
        if negated:
            return f"(?:(?![{items}])[{_WS}])" if items else f"[{_WS}]"
        return f"(?:[^{_WS}]|[{items}])" if items else f"[^{_WS}]"


def _class_char(char: str) -> str:
    if char in "\\]^-[&~|":
        return "\\" + char
    if char == "\t":
        return "\\t"
    if char == "\n":
        return "\\n"
    if char == "\r":
        return "\\r"
    return char


def compile_pattern(pattern: str) -> re.Pattern:
    """
    Checks a pattern against the supported subset and compiles it.

    Raises
    ------
    PatternError
        If the pattern is not supported or not valid; the message completes
        `"pattern" ...`.
    """

    if len(pattern) > MAX_PATTERN_LENGTH:
        raise PatternError(f"is longer than {MAX_PATTERN_LENGTH} characters")
    translated = _Translator(pattern).translate()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return re.compile(translated, re.ASCII)
    except (re.error, OverflowError, RecursionError) as error:
        raise _invalid(str(error)) from None
