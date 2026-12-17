"""Read and additively edit UTF-8 client JSON without rewriting untouched text."""

import json
import math
import re


_DECODER = json.JSONDecoder()
_SPACE = re.compile(r"[ \t\r\n]*")
_JSONC_SPACE = re.compile(r"(?:[ \t\r\n]+|//[^\r\n]*|/\*.*?\*/)*", re.DOTALL)
_LINE_END = re.compile(r"(\r\n?|\n)([ \t]*)\Z")
_READ_ONLY = object()


def _encode(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    except TypeError as exc:
        raise ValueError("Unsupported JSON value") from exc


class _Parser:
    """Walk source tokens once, optionally collecting non-overlapping edits in order."""

    def __init__(self, raw: bytes, jsonc: bool, replace_paths=()):
        self.text = raw.decode("utf-8")
        self.pos = 1 if self.text.startswith("\ufeff") else 0
        self.jsonc = jsonc
        self.space = _JSONC_SPACE if jsonc else _SPACE
        self.edits: list[tuple[int, int, str]] = []
        self.replace_paths = frozenset(replace_paths)

    def _skip(self):
        self.pos = self.space.match(self.text, self.pos).end()

    def _error(self, message):
        return json.JSONDecodeError(message, self.text, self.pos)

    def parse(self, updated=_READ_ONLY) -> dict:
        self._skip()
        if not self.text.startswith("{", self.pos):
            raise self._error("Expected a JSON object at the root")
        result = self._container(updated)
        self._skip()
        if self.pos != len(self.text):
            raise self._error("Extra content after root object")
        return result

    def _value(self, updated, path=()):
        start = self.pos
        if updated is not _READ_ONLY and path in self.replace_paths:
            original = self._value(_READ_ONLY)
            if _encode(original) != _encode(updated):
                self.edits.append((start, self.pos, _encode(updated)))
            return original
        if self.text.startswith(("{", "["), start):
            return self._container(updated, path)
        value, self.pos = _DECODER.raw_decode(self.text, start)
        if isinstance(value, float) and not math.isfinite(value):
            raise self._error("Non-finite JSON number")
        if updated is not _READ_ONLY:
            if isinstance(updated, (dict, list)):
                raise ValueError("Cannot replace a scalar with a container")
            # Python considers True, 1 and 1.0 equal. Preserve the requested JSON type.
            if type(value) is not type(updated) or value != updated:
                self.edits.append((start, self.pos, _encode(updated)))
        return value

    def _key(self, obj):
        if not self.text.startswith('"', self.pos):
            raise self._error("Expected a quoted object key")
        key, self.pos = _DECODER.raw_decode(self.text, self.pos)
        if key in obj:
            raise self._error("Duplicate object key")
        self._skip()
        if not self.text.startswith(":", self.pos):
            raise self._error("Expected ':' after object key")
        self.pos += 1
        self._skip()
        return key

    def _container(self, updated, path=()):
        is_object = self.text[self.pos] == "{"
        close = "}" if is_object else "]"
        original = {} if is_object else []
        if updated is not _READ_ONLY and not isinstance(updated, type(original)):
            raise ValueError("Cannot change a JSON container's type")

        self.pos += 1
        opening = last_end = self.pos
        self._skip()
        first = self.pos
        trailing = False
        while not self.text.startswith(close, self.pos):
            key = self._key(original) if is_object else len(original)
            child = _READ_ONLY
            if updated is not _READ_ONLY:
                # Check membership before lookup so a defaultdict cannot recreate a removed key.
                missing = key not in updated if is_object else key >= len(updated)
                if missing:
                    raise ValueError("Cannot remove existing JSON entries")
                child = updated[key]
            value = self._value(child, (*path, key))
            if is_object:
                original[key] = value
            else:
                original.append(value)

            last_end = self.pos
            self._skip()
            if self.text.startswith(close, self.pos):
                break
            if not self.text.startswith(",", self.pos):
                raise self._error(f"Expected ',' or '{close}'")
            self.pos += 1
            self._skip()
            if self.text.startswith(close, self.pos):
                if not self.jsonc:
                    raise self._error("Trailing comma in JSON")
                trailing = True

        if updated is not _READ_ONLY and len(updated) > len(original):
            if is_object:
                items = [f"{_encode(k)}: {_encode(v)}" for k, v in updated.items() if k not in original]
            else:
                items = [_encode(v) for v in updated[len(original):]]
            first_line = _LINE_END.search(self.text, opening, first) if original else None
            self._append(items, last_end, trailing, first_line, bool(original))
        self.pos += 1
        return original

    def _append(self, items, last_end, trailing, first_line, populated):
        if populated and not trailing:
            # Put the separator before any end-of-line comment on the old value.
            self.edits.append((last_end, last_end, ","))
        # Insert after comments but before the closing delimiter's own whitespace.
        closing_line = _LINE_END.search(self.text, last_end, self.pos)
        if closing_line:
            newline, indent = closing_line.groups()
            child_indent = first_line[2] if first_line else indent + ("\t" if "\t" in indent else "  ")
            where = closing_line.start()
            prefix = gap = newline + child_indent
        else:
            tail = self.text[last_end:self.pos]
            where = last_end + len(tail.rstrip(" \t"))
            gap = " "
            prefix = gap if populated or tail else ""
        insertion = prefix + ("," + gap).join(items) + ("," if trailing else "")
        self.edits.append((where, where, insertion))


def loads(raw: bytes, *, jsonc: bool = False) -> dict:
    """Read a UTF-8 object, optionally allowing comments and trailing commas."""
    return _Parser(raw, jsonc).parse()


def render(raw: bytes, updated: dict, *, jsonc: bool = False, replace_paths=()) -> bytes:
    """Edit additively except at explicitly authorized tuple paths.

    Selected subtrees may be replaced (including removals inside them). Comments
    inside a changed subtree are lost; all text outside it remains untouched.
    """
    parser = _Parser(raw, jsonc, replace_paths)
    parser.parse(updated)
    if not parser.edits:
        return raw

    pieces = []
    cursor = 0
    for start, end, replacement in parser.edits:
        pieces.extend((parser.text[cursor:start], replacement))
        cursor = end
    pieces.append(parser.text[cursor:])
    result = "".join(pieces).encode("utf-8")
    if loads(result, jsonc=jsonc) != updated:
        raise ValueError("Rendered JSON does not match the requested update")
    return result
