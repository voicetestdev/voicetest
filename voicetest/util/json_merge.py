import json
from typing import Any
from typing import cast


WRAPPER_KEYS = ("conversationFlow", "retellLlmData")
IDENTITY_KEYS = (
    "id",
    "name",
    "node_id",
    "tool_id",
    "destination_state_name",
    "destination_node_id",
)

_MISSING = object()


def _wrapper(data: Any) -> str | None:
    if isinstance(data, dict):
        for key in WRAPPER_KEYS:
            if isinstance(cast(dict[str, Any], data).get(key), dict):
                return key
    return None


def _body(data: Any) -> Any:
    key = _wrapper(data)
    return data[key] if key else data


def _identity_key(*lists: list[Any]) -> str | None:
    items: list[Any] = [item for items in lists for item in items]
    if not items or not all(isinstance(item, dict) for item in items):
        return None
    for key in IDENTITY_KEYS:
        if all(
            all(key in item for item in items)
            and len({json.dumps(item[key], sort_keys=True) for item in items}) == len(items)
            for items in lists
        ):
            return key
    return None


def _ident(item: dict[str, Any], key: str) -> str:
    return json.dumps(item[key], sort_keys=True)


def _merge_list(original: list[Any], base: list[Any], new: list[Any]) -> list[Any]:
    key = _identity_key(original, base, new)
    if key is None:
        if len(original) == len(base) == len(new):
            return [_merge(o, b, n) for o, b, n in zip(original, base, new, strict=True)]
        return new
    base_by = {_ident(item, key): item for item in base}
    new_by = {_ident(item, key): item for item in new}
    merged: list[Any] = []
    for item in original:
        ident = _ident(item, key)
        if ident not in base_by:
            merged.append(item)
        elif ident in new_by:
            merged.append(_merge(item, base_by[ident], new_by[ident]))
    present = {_ident(item, key) for item in merged}
    for position, item in enumerate(new):
        ident = _ident(item, key)
        if ident in present or ident in base_by:
            continue
        previous = [_ident(n, key) for n in new[:position]]
        index = next(
            (i + 1 for i in range(len(merged) - 1, -1, -1) if _ident(merged[i], key) in previous),
            0,
        )
        merged.insert(index, item)
        present.add(ident)
    return merged


def _merge(original: Any, base: Any, new: Any) -> Any:
    if base == new:
        return original
    if isinstance(original, dict) and isinstance(base, dict) and isinstance(new, dict):
        base_d = cast(dict[Any, Any], base)
        new_d = cast(dict[Any, Any], new)
        merged = dict(cast(dict[Any, Any], original))
        for key in base_d.keys() | new_d.keys():
            b, n = base_d.get(key, _MISSING), new_d.get(key, _MISSING)
            if b == n:
                continue
            if n is _MISSING:
                merged.pop(key, None)
            elif key in original and b is not _MISSING:
                merged[key] = _merge(original[key], b, n)
            else:
                merged[key] = n
        return merged
    if isinstance(original, list) and isinstance(base, list) and isinstance(new, list):
        return _merge_list(cast(list[Any], original), cast(list[Any], base), cast(list[Any], new))
    return new


def three_way_merge(original: Any, base: Any, new: Any) -> Any:
    if _wrapper(original) == _wrapper(base) == _wrapper(new):
        return _merge(original, base, new)
    result = dict(cast(dict[Any, Any], original)) if isinstance(original, dict) else original
    body = _merge(_body(original), _body(base), _body(new))
    key = _wrapper(original)
    if key:
        result[key] = body
        return result
    return body


def dumps_like(data: Any, original: bytes) -> bytes:
    text = original.decode()
    indent: int | None = None
    lines = text.splitlines()
    if len(lines) > 1:
        second = lines[1]
        indent = len(second) - len(second.lstrip(" ")) or None
    compact = indent is None and ", " not in text and ": " not in text
    out = json.dumps(
        data,
        indent=indent,
        ensure_ascii=text.isascii() and "\\u" in text,
        separators=(",", ":") if compact else None,
    )
    if text.endswith("\n"):
        out += "\n"
    return out.encode()
