"""gate_busy.py < `sd gate status --json`: which gates hold or wait for a slot.

Exit 0 with their labels on stdout, 3 with none; any other code is no
answer, and its reason is on stderr.
"""

import json
import sys


def busy(status):
    """The labels of the gates in STATUS; ValueError when it has another shape."""
    labels = []
    for key in ("holders", "waiters"):
        rows = status.get(key) if isinstance(status, dict) else None
        if not isinstance(rows, list):
            raise ValueError(f"no {key} list")
        for row in rows:
            label = row.get("label") if isinstance(row, dict) else None
            labels.append(" ".join(str(label or "a gate").split()))
    return labels


if __name__ == "__main__":
    try:
        found = busy(json.load(sys.stdin))
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError too
        print(f"gate status not read: {exc}", file=sys.stderr)
        sys.exit(1)
    print(", ".join(dict.fromkeys(found)))
    sys.exit(0 if found else 3)
