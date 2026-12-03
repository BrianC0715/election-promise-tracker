"""Validate data/mayors.json: JSON Schema + invariants the schema cannot express.

  python -m agent.validate_data      # exit 1 and list problems if invalid
"""
from __future__ import annotations

import sys

from jsonschema import Draft202012Validator

from .common import MAYORS_PATH, SCHEMA_PATH, STATUS_ORDER, STATUS_PROGRESS, load_json


def validate_data(data: dict) -> list[str]:
    schema = load_json(SCHEMA_PATH)
    errors = [f"{'/'.join(map(str, e.path))}: {e.message}" for e in Draft202012Validator(schema).iter_errors(data)]
    if errors:
        return errors
    seen_m, seen_p = set(), set()
    for m in data["mayors"]:
        if m["id"] in seen_m:
            errors.append(f"duplicate mayor id {m['id']}")
        seen_m.add(m["id"])
        prefixes = {p["id"].split("-")[0] for p in m["promises"]}
        if len(prefixes) != 1:
            errors.append(f"{m['id']}: promise ids use several prefixes {sorted(prefixes)}")
        for p in m["promises"]:
            if p["id"] in seen_p:
                errors.append(f"duplicate promise id {p['id']}")
            seen_p.add(p["id"])
            if STATUS_PROGRESS[p["status"]] != p["progress"]:
                errors.append(f"{p['id']}: progress {p['progress']} does not match status {p['status']}")
            # status may only be above NOT_STARTED if an evidence entry justifies it
            if p["status"] != "NOT_STARTED":
                effects = [e.get("statusEffect") for e in p["evidence"] if e.get("statusEffect")]
                if not effects or max(STATUS_ORDER.index(s) for s in effects) < STATUS_ORDER.index(p["status"]):
                    errors.append(f"{p['id']}: status {p['status']} has no supporting evidence entry")
            for e in p["evidence"]:
                if e.get("statusEffect") and e.get("preTerm"):
                    errors.append(f"{p['id']}: pre-term evidence must not change status")
                if e.get("tier") == "B" and e.get("statusEffect") and not e.get("approvedBy"):
                    errors.append(f"{p['id']}: media evidence changed status without human approval")
    return errors


def main() -> int:
    errors = validate_data(load_json(MAYORS_PATH))
    for e in errors:
        print("INVALID:", e)
    print("data OK" if not errors else f"{len(errors)} problem(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
