"""Conservative local prompt budgeting; optional history is removed in whole turns."""

import json
from collections.abc import Mapping
from typing import Any

from pydantic import JsonValue


def estimated_tokens(value: object) -> int:
    # Two ASCII-escaped bytes/token is a conservative heuristic, not a tokenizer.
    # Escaping deliberately overestimates most Unicode text; actual usage is settled.
    return (len(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()) + 1) // 2


class ContextOverflow(ValueError):
    pass


def assemble(
    required: Mapping[str, JsonValue],
    snapshot: Mapping[str, Any],
    *,
    overhead: int,
    target: int = 12000,
    window: int = 32000,
    output: int = 2500,
    thinking: int = 1024,
) -> tuple[dict[str, JsonValue], int]:
    """Never truncate current instructions, evidence or paired tool messages.

    Snapshot material is untrusted continuity data, never evidence or system policy.
    Preferences have priority over summary and complete recent conversation turns.
    """
    limit = min(target, window - output - thinking)
    result = dict(required)
    if estimated_tokens(result) + overhead > limit:
        raise ContextOverflow("Required research context exceeds the prompt budget")
    continuity: dict[str, JsonValue] = {}
    for key in ("memories", "summary", "recent_turns"):
        value = snapshot.get(key)
        if not value:
            continue
        if key == "summary":
            options = [value]
        else:
            options = list(value)
            if key == "recent_turns":
                options.reverse()
        selected: list[JsonValue] = []
        for item in options:
            candidate: JsonValue = item if key == "summary" else [*selected, item]
            proposed = {**result, "continuity": {**continuity, key: candidate}}
            if estimated_tokens(proposed) + overhead <= limit:
                selected.append(item)
        if selected:
            continuity[key] = selected[0] if key == "summary" else selected
            if key == "recent_turns":
                continuity[key] = list(reversed(selected))
    if continuity:
        result["continuity"] = continuity
    return result, estimated_tokens(result) + overhead
