# local-obsidian-review

Retired (sd:13529): it filed the daily `Review Queue` brief, and the
dashboard's queues show the same rows.

`obsidian-review.sh run` now prints one fixed `SD_REPORT_ATTENTION` line
asking to delete the `obsidian-review-daily` job file, and exits 0, so an
installed job neither fails nor files a brief. Delete this folder once no
machine's config holds that job file (sd:13834).

Test: `python3 local-obsidian-review/tests/test_retired.py -v`.
