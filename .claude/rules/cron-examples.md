---
paths:
  - "local-cron-jobs/examples/**"
---

# A fix to an example job names its installed port

- The cron stage replaces an untouched config-folder copy of an older example and reads an edited one `DIFFERS` when it still holds a line the example dropped, schedule and comments aside (system sd:11520, sd:11978).
- A PR that changes `local-cron-jobs/examples/<job>.job` names, in its body, the port for an edited or `CRON_JOBS_EXTRA_DIRS` copy, or says why none needs it: those copies keep the old text (system sd:9112).
- The lane review blocks a PR that changes an example job and names neither.

# A JOB_COMMAND is one line

- Put shell logic in a tracked script under the tool that owns it and make `JOB_COMMAND=` name the call: inline multi-line shell has no tests and no `help` (system sd:13527, sd:13528).
- `local-cron-jobs/tests/test_job_shape.py` enforces it; its `ALLOWED_MULTILINE` entries carry their reasons.
