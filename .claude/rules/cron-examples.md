---
paths:
  - "local-cron-jobs/examples/**"
---

# A fix to an example job names its installed port

- The cron stage replaces an untouched config-folder copy of an older example and reads an edited one `DIFFERS` when it still holds a line the example dropped, schedule and comments aside (system sd:11520, sd:11978).
- A PR that changes `local-cron-jobs/examples/<job>.job` names, in its body, the port for an edited or `CRON_JOBS_EXTRA_DIRS` copy, or says why none needs it: those copies keep the old text (system sd:9112).
- The lane review blocks a PR that changes an example job and names neither.
