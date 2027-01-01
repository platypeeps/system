"""Print the LLM and embedding provider the server will load; exit 1 on a mismatch.

`graphiti-mcp.sh start` pipes this into the image, so the image's own config
loader answers, not our reading of it (sd:16715). The server never read
GRAPHITI_LLM_PROVIDER, and without a key it falls back to OpenAI in silence.
No key is printed. Stdlib and the server's own modules only.
"""

import os
import sys

sys.path.insert(0, "src")
from config.schema import GraphitiConfig  # noqa: E402

config = GraphitiConfig()
problems = []
for name, prefix, part in (("LLM", "LLM", config.llm), ("embedding", "EMBEDDER", config.embedder)):
    print(f"graphiti-mcp: {name} provider {part.provider}, model {part.model}")
    for field in ("provider", "model"):
        wanted, loaded = os.environ.get(f"{prefix}__{field.upper()}"), getattr(part, field)
        if wanted is not None and wanted != loaded:
            problems.append(f"{name} {field} mismatch: {wanted} is configured, the server loads {loaded}")
    key = getattr(getattr(part.providers, part.provider, None), "api_key", None)
    if not key or key.startswith("change-me"):
        problems.append(f"the {name} provider {part.provider} has no API key")
for problem in problems:
    print(f"graphiti-mcp: {problem}", file=sys.stderr)
sys.exit(1 if problems else 0)
