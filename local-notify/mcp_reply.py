"""Read one MCP tools/call reply on stdin: `python3 mcp_reply.py <request id>`.

Exit 0 and print the tool's text when the reply to that request reports
success. Exit 1 with the reason on stderr for a tool error, a JSON-RPC error,
or a reply that answers nothing readable: then the outcome is unknown, and a
caller that sent a mail must not send it again. The reply is one JSON object
or a stream of server-sent events; notify.sh matched `"isError":false` as
text, so a space in the JSON made a delivered mail look failed (sd:16708).
"""

import json
import re
import sys


def messages(raw):
    """Each JSON value of RAW, one JSON text or the data of its events."""
    # Only these three end a line of a stream; str.splitlines also cuts at
    # U+2028, which JSON may hold unescaped. A CRLF is one end, not two (sd:16853).
    events = re.split(r"(?:\r\n|\r(?!\n)|\n){2}", raw)
    data = ["\n".join(line[5:] for line in re.split(r"\r\n|\r|\n", event) if line.startswith("data:"))
            for event in events]
    for text in [raw, *data]:
        try:
            yield json.loads(text)
        except (ValueError, RecursionError):
            continue


def tool_text(raw, request):
    """The text the tool gave to REQUEST; ValueError with the reason otherwise."""
    found = [message for message in messages(raw) if isinstance(message, dict)]
    reply = next((m for m in found if m.get("id") == request and ("result" in m or "error" in m)), None)
    # A server that could not read the request answers with an id of its own.
    reply = reply or next((m for m in found if "error" in m), {})
    if "error" in reply:
        raise ValueError(f"error: {json.dumps(reply['error'])}")
    result = reply.get("result")
    content = result.get("content") if isinstance(result, dict) else None
    failed = result.get("isError", False) if isinstance(result, dict) else None
    if not isinstance(content, list) or not isinstance(failed, bool):
        raise ValueError(f"no readable reply, so the outcome is unknown: {raw.strip()[-200:] or 'empty'}")
    text = "\n".join(part["text"] for part in content
                     if isinstance(part, dict) and isinstance(part.get("text"), str))
    if failed:
        raise ValueError(f"the tool failed: {text}")
    return text


def main():
    try:
        text = tool_text(sys.stdin.buffer.read().decode("utf-8", "replace"), int(sys.argv[1]))
    except ValueError as error:
        sys.stderr.buffer.write(f"notify.sh: workspace-mcp: {str(error)[:300]}\n".encode("utf-8", "replace"))
        return 1
    # A lone surrogate is legal in JSON and must not fail a delivered mail.
    sys.stdout.buffer.write(f"{text}\n".encode("utf-8", "replace"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
