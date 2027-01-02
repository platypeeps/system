"""Print the LLM and embedding provider the server will load; exit 4 on a mismatch.

`graphiti-mcp.sh start` pipes this into the image, so the image's own config
loader answers, not our reading of it (sd:16715). The server never read
GRAPHITI_LLM_PROVIDER, and without a key it falls back to OpenAI in silence.
Docker and a Python traceback exit 1, so a mismatch has a code of its own
(sd:16853). No key is printed. Stdlib and the server's own modules only.
"""

import os
import sys

sys.path.insert(0, "src")
from config.schema import GraphitiConfig  # noqa: E402

config = GraphitiConfig()
problems = []
for name, prefix, part in (("LLM", "LLM", config.llm), ("embedding", "EMBEDDER", config.embedder)):
    print(f"graphiti-mcp: {name} provider {part.provider}, model {part.model}")
    wanted = os.environ.get(f"{prefix}__PROVIDER", part.provider)
    if wanted != part.provider:
        problems.append(f"{name} provider mismatch: {wanted} is configured, the server loads {part.provider}")
    key = getattr(getattr(part.providers, part.provider, None), "api_key", None)
    if not key or key.startswith("change-me"):
        problems.append(f"the {name} provider {part.provider} has no API key")
for problem in problems:
    print(f"graphiti-mcp: {problem}", file=sys.stderr)
sys.exit(4 if problems else 0)
