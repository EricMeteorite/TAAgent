"""Edit individual MCP entries while preserving an editor's surrounding JSONC."""

import json
import re


_STRING = r'"(?:\\.|[^"\\])*"'
_COMMENTS = re.compile(_STRING + r"|//[^\r\n]*|/\*.*?\*/", re.DOTALL)
_TRAILING_COMMA = re.compile(_STRING + r"|,(?=\s*[}\]])")
_DECODER = json.JSONDecoder()


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("配置中有重复键")
    return result


def _scan(source):
    # Keep identical offsets between the editable source and the strict JSON.
    raw = _COMMENTS.sub(lambda m: m[0] if m[0][0] == '"' else " " * len(m[0]), source)
    def trailing(match):
        if match[0] != ",":
            return match[0]
        pos = match.start() - 1
        while pos >= 0 and raw[pos].isspace():
            pos -= 1
        return " " if pos >= 0 and raw[pos] not in "{[," else ","

    clean = _TRAILING_COMMA.sub(trailing, raw)
    return json.loads(clean, object_pairs_hook=_unique), raw, clean


def load(source):
    return _scan(source)[0]


def _skip(text, start):
    while start < len(text) and text[start].isspace():
        start += 1
    return start


def _members(text, opening):
    """Return source offsets of each key and value of one validated object."""
    fields = {}
    pos = _skip(text, opening + 1)
    while text[pos] != "}":
        key_start = pos
        key, pos = _DECODER.raw_decode(text, pos)
        value_start = _skip(text, _skip(text, pos) + 1)
        _, value_end = _DECODER.raw_decode(text, value_start)
        fields[key] = (key_start, value_start, value_end)
        pos = _skip(text, value_end)
        if text[pos] == ",":
            pos = _skip(text, pos + 1)
    return fields


def edit(source, section, key, value):
    """Set one server, or remove it when value is None."""
    document, raw, clean = _scan(source)
    opening = _skip(clean, 0)
    fields = _members(clean, opening)
    if section in fields:
        opening = fields[section][1]
        fields = _members(clean, opening)
    elif value is None:
        return source
    else:
        key, value = section, {key: value}

    newline = "\r\n" if "\r\n" in source else "\n"
    indent = "    " if section in document else "  "
    if value is not None:
        formatted = json.dumps(value, indent=2, ensure_ascii=False).replace("\n", newline + indent)
        if key in fields:
            _, start, end = fields[key]
            return source[:start] + formatted + source[end:]
        new = newline + indent + json.dumps(key) + ": " + formatted
        new += "," if fields else newline
        return source[:opening + 1] + new + source[opening + 1:]

    if key not in fields:
        return source
    start, _, end = fields[key]
    comma = _skip(raw, end)
    if raw[comma] == ",":
        return source[:start] + source[end:comma] + source[comma + 1:]
    prior = [v[2] for v in fields.values() if v[2] <= start]
    if prior:
        comma = _skip(raw, prior[-1])
        return source[:comma] + source[comma + 1:start] + source[end:]
    return source[:start] + source[end:]
