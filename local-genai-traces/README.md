# local-genai-traces

Renamed to [`local-telemetry`](../local-telemetry/README.md) (sd:12652).

`genai-traces.sh` here runs `local-telemetry/telemetry.sh` with the same
arguments, so an installed cron job, a machine profile's service line or a
note that names the old path keeps working. Its `help` only names the
new tool, so local-health-check's status sweep checks the collector
once, not twice. Remove this folder once no
caller names it.

The first `telemetry.sh start` or `update` after the rename moves the
`storage/` and `state/` this folder kept into `local-telemetry/`, with the
containers stopped.
