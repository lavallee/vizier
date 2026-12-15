"""A small, stdlib-only RFC 6902 JSON Patch applier (and RFC 6901 pointers).

`vizier review-spec` expresses each fix as a JSON Patch against the chart spec
it was given, so the agent that made the chart can apply it mechanically. This
module is what vizier itself uses to apply those patches (to build the fixed
spec, and in the tests that prove a patch clears its finding). It implements
all six operations — add, remove, replace, move, copy, test — and never
mutates its input.
"""

from __future__ import annotations

import copy
from typing import Any


class JsonPatchError(ValueError):
    """A patch operation could not be applied."""


def escape(token: str) -> str:
    """One reference token, escaped for a JSON Pointer (`~` → `~0`, `/` → `~1`)."""
    return str(token).replace("~", "~0").replace("/", "~1")


def pointer(*tokens: Any) -> str:
    """Build a JSON Pointer from tokens: pointer("layer", 0, "mark") == "/layer/0/mark"."""
    return "".join("/" + escape(str(t)) for t in tokens)


def parse_pointer(ptr: str) -> list[str]:
    if ptr == "":
        return []
    if not ptr.startswith("/"):
        raise JsonPatchError(f"JSON Pointer must start with '/': {ptr!r}")
    return [t.replace("~1", "/").replace("~0", "~") for t in ptr[1:].split("/")]


def _index(container: list, token: str, *, for_add: bool = False) -> int:
    if for_add and token == "-":
        return len(container)
    if not token.isdigit() or (token != "0" and token.startswith("0")):
        raise JsonPatchError(f"bad array index {token!r}")
    i = int(token)
    hi = len(container) if for_add else len(container) - 1
    if i > hi:
        raise JsonPatchError(f"array index {i} out of range")
    return i


def resolve(doc: Any, ptr: str) -> Any:
    """The value at `ptr` (raises JsonPatchError if it does not exist)."""
    cur = doc
    for t in parse_pointer(ptr):
        if isinstance(cur, dict):
            if t not in cur:
                raise JsonPatchError(f"no member {t!r} at {ptr!r}")
            cur = cur[t]
        elif isinstance(cur, list):
            cur = cur[_index(cur, t)]
        else:
            raise JsonPatchError(f"cannot descend into a scalar at {ptr!r}")
    return cur


def exists(doc: Any, ptr: str) -> bool:
    try:
        resolve(doc, ptr)
        return True
    except JsonPatchError:
        return False


def _parent(doc: Any, ptr: str) -> tuple[Any, str]:
    toks = parse_pointer(ptr)
    if not toks:
        raise JsonPatchError("the root has no parent")
    parent_ptr = "".join("/" + escape(t) for t in toks[:-1])
    return resolve(doc, parent_ptr), toks[-1]


def _add(doc: Any, ptr: str, value: Any) -> Any:
    if ptr == "":
        return value
    parent, last = _parent(doc, ptr)
    if isinstance(parent, dict):
        parent[last] = value
    elif isinstance(parent, list):
        parent.insert(_index(parent, last, for_add=True), value)
    else:
        raise JsonPatchError(f"cannot add into a scalar at {ptr!r}")
    return doc


def _remove(doc: Any, ptr: str) -> tuple[Any, Any]:
    if ptr == "":
        raise JsonPatchError("cannot remove the root")
    parent, last = _parent(doc, ptr)
    if isinstance(parent, dict):
        if last not in parent:
            raise JsonPatchError(f"no member {last!r} to remove at {ptr!r}")
        return doc, parent.pop(last)
    if isinstance(parent, list):
        return doc, parent.pop(_index(parent, last))
    raise JsonPatchError(f"cannot remove from a scalar at {ptr!r}")


def apply_patch(doc: Any, patch: list[dict[str, Any]]) -> Any:
    """Apply an RFC 6902 patch; returns a new document (the input is untouched)."""
    out = copy.deepcopy(doc)
    for op in patch:
        kind = op.get("op")
        path = op.get("path")
        if path is None:
            raise JsonPatchError(f"operation without a path: {op}")
        if kind == "add":
            out = _add(out, path, copy.deepcopy(op["value"]))
        elif kind == "remove":
            out, _ = _remove(out, path)
        elif kind == "replace":
            if path == "":
                out = copy.deepcopy(op["value"])
                continue
            resolve(out, path)  # must exist
            out, _ = _remove(out, path)
            out = _add(out, path, copy.deepcopy(op["value"]))
        elif kind == "move":
            frm = op["from"]
            if path.startswith(frm + "/"):
                raise JsonPatchError("cannot move a value into its own child")
            out, val = _remove(out, frm)
            out = _add(out, path, val)
        elif kind == "copy":
            out = _add(out, path, copy.deepcopy(resolve(out, op["from"])))
        elif kind == "test":
            if resolve(out, path) != op["value"]:
                raise JsonPatchError(f"test failed at {path!r}")
        else:
            raise JsonPatchError(f"unknown op {kind!r}")
    return out
