# local-obsidian-review

Daily digest of the decision queues, filed as the day's `Review Queue`
brief on the dashboard's Today. It reads the base rows of five `sdw` kinds from
the workflow database (`sd_db.records`), their source since pack sd:4627; it
reads no vault note (sd:5134). Each card's Open link is the row on the
dashboard's Tasks page (`/tasks?row=<id>`), where its stage moves; the nightly
accept routines (blog-idea-accept, tips-accept) then act on that stage.

## Queues

| Queue | kind | digest picks up |
|---|---|---|
| Blog Ideas | `sdw.blog-idea` | stage `inbox` |
| Skill Proposals | `sdw.skill-proposal` | stage `proposed` |
| Tips and Tricks | `sdw.tip` | stage `inbox` |
| Topics | `sdw.topic` | stage `candidate` |
| Market Watch | `sdw.market` | stage `candidate` |

Tips already in `ready` are only counted in the footer.

## Usage

```
./obsidian-review.sh list   # print pending decisions per queue, files nothing
./obsidian-review.sh run    # list + file the digest as a brief (obsidian-review-daily cron job)
```

No pending decisions = no brief; `run` exits 1 when the base rows cannot be
read or `sd reports brief add` failed, so the run's report on Today covers a
lost digest, not findings. A failed read is never an empty queue.

## How it works

- The rows come from `sd_db.records.list_rows` over a read-only connection,
  imported from the command pack's `lib/` (`SD_PACK_ROOT`, default
  `~/repos/platypeeps/sd-workflow`).
- The Markdown brief is built by an embedded python3 heredoc and filed
  with `sd reports brief add --replace`, so a rerun the same day replaces it.
- Cron: `<config>/cron-jobs/jobs/obsidian-review-daily.job` (examples in `local-cron-jobs/examples/`), 07:30 daily —
  after market-watch (03:00) and vault-cleanup (06:52) refresh the queues.
- Environment: `SD_PACK_ROOT`,
  `OBSIDIAN_REVIEW_TODAY` (the `YYYY-MM-DD` row ages count from;
  default today, and the suite pins it).

## Ordering

The digest is grouped by queue in a fixed order, and scored highest-first
inside each one. Each queue shows its twelve highest-scored cards. It never
writes a row.

## Tests

```sh
./obsidian-review.sh test
```

Runs offline against a fake repo root: a copy of the entrypoint, a stub `sd`
on PATH, and a fixture workflow database under a
temporary HOME, built with the pack's `sd_db`, whose Blog Ideas queue is
deliberately over the twelve-card cap. Nothing reaches the network or a real
store. The golden files in `tests/fixtures/` are the digest, with the dates
templated so they do not go stale; two of the tests assert the brief is
still byte-for-byte that.
The harness passes its own date to the script in
`OBSIDIAN_REVIEW_TODAY`. Without that, a run that crossed midnight
counted every age one day older than the golden and failed.
