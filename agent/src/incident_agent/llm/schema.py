"""Tool schemas as every provider can read them.

The MCP server's schemas come from Pydantic, which puts enums in `$defs` and points at
them with `$ref`. Not every provider resolves references (and a small local model is
easily confused by them), so the references are replaced by what they point at.
"""

import copy
from typing import Any


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    defs: dict[str, Any] = schema.get("$defs", {})

    def resolve(node: Any, seen: frozenset[str]) -> Any:
        if isinstance(node, list):
            return [resolve(item, seen) for item in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str):
            name = ref.removeprefix("#/$defs/")
            if name == ref or name not in defs:
                raise ValueError(f"unsupported schema reference {ref!r}")
            if name in seen:
                raise ValueError(f"recursive schema reference {ref!r}")
            # Keywords next to the $ref (a description, a default) win over the target's.
            target = resolve(defs[name], seen | {name})
            rest = {k: resolve(v, seen) for k, v in node.items() if k != "$ref"}
            return {**target, **rest}
        return {k: resolve(v, seen) for k, v in node.items() if k != "$defs"}

    result = resolve(copy.deepcopy(schema), frozenset())
    assert isinstance(result, dict)
    return result
