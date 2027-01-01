"""Does a /v1/models reply on stdin name the wanted run (sd:16700)?

    served.py WANTED < REPLY

Exits 0 when a card's `run` is WANTED: Kev sets it to the --run it loaded,
and it loads a fallback run when that one is missing. Otherwise prints why
not, for `kev.sh status`, and exits 1.
"""

import json
import sys


def main():
    wanted = sys.argv[1]
    try:
        cards = json.loads(sys.stdin.buffer.read())["models"]
        runs = {card["run"] for card in cards if isinstance(card["run"], str)}
    except (ValueError, LookupError, TypeError, RecursionError):
        runs = set()
    if wanted in runs:
        return 0
    print(f"serves {', '.join(map(ascii, sorted(runs)))}, not {wanted!a}" if runs else
          "answered HTTP 200 but names no served model")
    return 1


if __name__ == "__main__":
    sys.exit(main())
