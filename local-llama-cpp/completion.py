"""Print the message of the chat completion on stdin (sd:16701).

For `llama-cpp.sh test`. Exits 1, with the start of the reply on stderr,
when it holds none: llama-server can answer HTTP 200 with an error body. A
reasoning model that spends its tokens thinking leaves `content` empty.
"""

import json
import sys


def main():
    reply = sys.stdin.buffer.read()
    try:
        message = json.loads(reply)["choices"][0]["message"]
        text = message.get("content") or message.get("reasoning_content")
        if text.strip():
            sys.stdout.reconfigure(errors="backslashreplace")
            print(text)
            return 0
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError):
        pass
    print(f"llama-cpp: no completion in the reply: {reply[:300]!a}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
