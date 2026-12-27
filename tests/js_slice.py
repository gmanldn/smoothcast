"""Cut named functions out of the page script by structure, not by neighbours (#10004).

A slice written as ``js[js.index("function a("):js.index("function b(")]`` also takes
whatever is later written between the two, so an unrelated feature can break the test
(the playlist opener did exactly that to the #4459 duplicate-add journey). ``function``
returns one declaration, from its ``function`` keyword to its own closing brace, and
``functions`` joins several in the order asked for.

The scanner skips strings, template literals (with nested ``${}``), comments and regular
expression literals, so a brace inside any of them is not counted.
"""
from __future__ import annotations

import re

# A ``/`` starts a regular expression after one of these, and divides anywhere else.
_REGEX_AFTER = "(,=:[!&|?{};+-*%<>~^"
_REGEX_WORDS = ("return", "typeof", "case", "in", "of", "delete", "void", "throw", "new", "else", "do")


class SliceError(ValueError):
    """The page script has no such declaration, or it never closes."""


def _regex_may_start(js: str, at: int) -> bool:
    i = at - 1
    while i >= 0 and js[i].isspace():
        i -= 1
    if i < 0 or js[i] in _REGEX_AFTER:
        return True
    end = i + 1
    while i >= 0 and (js[i].isalnum() or js[i] in "_$"):
        i -= 1
    return js[i + 1:end] in _REGEX_WORDS


def _skip_quoted(js: str, at: int) -> int:
    """Index just past the string that opens at ``at``."""
    quote, i = js[at], at + 1
    while i < len(js):
        if js[i] == "\\":
            i += 2
        elif js[i] == quote:
            return i + 1
        elif js[i] == "\n":
            break
        else:
            i += 1
    raise SliceError(f"unterminated string at offset {at}")


def _skip_regex(js: str, at: int) -> int:
    i, in_class = at + 1, False
    while i < len(js) and js[i] != "\n":
        if js[i] == "\\":
            i += 2
            continue
        if js[i] == "[":
            in_class = True
        elif js[i] == "]":
            in_class = False
        elif js[i] == "/" and not in_class:
            return i + 1
        i += 1
    raise SliceError(f"unterminated regular expression at offset {at}")


def _skip_template(js: str, at: int) -> int:
    i = at + 1
    while i < len(js):
        if js[i] == "\\":
            i += 2
        elif js[i] == "`":
            return i + 1
        elif js.startswith("${", i):
            i = _close(js, i + 1)
        else:
            i += 1
    raise SliceError(f"unterminated template literal at offset {at}")


def _close(js: str, at: int) -> int:
    """Index just past the brace that closes the ``{`` at ``at``."""
    depth, i = 0, at
    while i < len(js):
        char = js[i]
        if char in "\"'":
            i = _skip_quoted(js, i)
        elif char == "`":
            i = _skip_template(js, i)
        elif js.startswith("//", i):
            end = js.find("\n", i)
            i = len(js) if end < 0 else end
        elif js.startswith("/*", i):
            end = js.find("*/", i + 2)
            if end < 0:
                raise SliceError(f"unterminated comment at offset {i}")
            i = end + 2
        elif char == "/" and _regex_may_start(js, i):
            i = _skip_regex(js, i)
        else:
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if not depth:
                    return i + 1
            i += 1
    raise SliceError(f"unclosed block at offset {at}")


def _parameters_end(js: str, at: int) -> int:
    """Index just past the ``)`` matching the ``(`` at ``at`` (defaults may hold braces)."""
    depth, i = 0, at
    while i < len(js):
        char = js[i]
        if char in "\"'":
            i = _skip_quoted(js, i)
        elif char == "`":
            i = _skip_template(js, i)
        elif char == "{":
            i = _close(js, i)
        else:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if not depth:
                    return i + 1
            i += 1
    raise SliceError(f"unclosed parameter list at offset {at}")


def declarations(js: str, name: str = r"[A-Za-z_$][\w$]*") -> list[tuple[str, int, int]]:
    """``(name, start, parameters_start)`` of each ``function name(`` in one pass."""
    pattern = rf"(?<![\w$.])(?:async\s+)?function\s*\*?\s*({name})\s*\("
    return [(match.group(1), match.start(), match.end() - 1) for match in re.finditer(pattern, js)]


def cut(js: str, start: int, parameters: int) -> str:
    """The declaration starting at ``start`` whose parameter list opens at ``parameters``."""
    body = js.find("{", _parameters_end(js, parameters))
    if body < 0:
        raise SliceError(f"declaration at offset {start} has no body")
    return js[start:_close(js, body)]


def function(js: str, name: str, params: str | None = None) -> str:
    """The source of ``function name(...){...}`` (``async`` kept); exactly one must match.

    Two helpers may share a name in different scopes: ``params`` then picks the one whose
    parameter list is exactly that text, for example ``"it,type"``.
    """
    found = [(start, paren) for _, start, paren in declarations(js, re.escape(name))
             if params is None or js[paren + 1:_parameters_end(js, paren) - 1] == params]
    if len(found) != 1:
        wanted = f"{name}({params})" if params is not None else f"{name}()"
        raise SliceError(f"expected one declaration of {wanted}, found {len(found)}")
    return cut(js, *found[0])


def functions(js: str, *names: str | tuple[str, str]) -> str:
    """Several declarations, one per line, in the order given; ``(name, params)`` picks by signature."""
    return "\n".join(function(js, *((name,) if isinstance(name, str) else name)) for name in names) + "\n"
