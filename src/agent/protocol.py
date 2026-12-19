"""Parse the protocol fields required by CONTRACT.md §5."""
from __future__ import annotations

import json
from pathlib import Path

KINDS = {"inclusion", "exclusion"}
CATEGORIES = {"demographic", "condition", "medication", "observation", "procedure", "temporal"}


def load_protocol(path: str | Path) -> dict:
    protocol = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(protocol, dict) or not all(protocol.get(k) for k in ("protocol_id", "title", "version")):
        raise ValueError("Protocol requires protocol_id, title and version")
    criteria = protocol.get("criteria")
    if not isinstance(criteria, list) or not criteria:
        raise ValueError("Protocol requires a nonempty criteria list")
    seen = set()
    for criterion in criteria:
        if not isinstance(criterion, dict):
            raise ValueError("Each criterion must be an object")
        identifier = criterion.get("criterion_id")
        if not isinstance(identifier, str) or not identifier or identifier in seen:
            raise ValueError(f"Invalid or duplicate criterion_id: {identifier!r}")
        seen.add(identifier)
        if criterion.get("kind") not in KINDS or criterion.get("category") not in CATEGORIES:
            raise ValueError(f"Invalid kind or category for {identifier}")
        if not isinstance(criterion.get("text"), str) or not criterion["text"].strip():
            raise ValueError(f"Missing text for {identifier}")
        for field in ("time_window", "predicate"):
            if field in criterion and criterion[field] is not None and not isinstance(criterion[field], dict):
                raise ValueError(f"Invalid {field} for {identifier}")
    return protocol
