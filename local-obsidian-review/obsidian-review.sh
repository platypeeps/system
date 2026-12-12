#!/bin/sh
# Daily digest of the decision queues (Blog Ideas, Skill Proposals,
# Tips and Tricks, Topics, Market Watch), filed as a brief on the dashboard's
# Today. It reads the base rows in the workflow database, their source since
# pack sd:4627, never the vault notes (sd:5134). Each card opens the row on the
# dashboard's Tasks page, where its stage moves; the nightly accept routines
# act on that stage.
# Usage: obsidian-review.sh run|list|test
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
. "$DIR/../lib/config.sh"
# The command pack's lib/ holds sd_db, as for `sd-db` (sd:3279).
PACK_LIB="${SD_PACK_ROOT:-$HOME/repos/platypeeps/sd-workflow}/lib"

# <config>/obsidian-review/.env (outside the checkout; <config> is $SYSTEM_TOOLS_CONFIG,
# default ~/.config/system) provides defaults only; an exported value wins.
st_source_env obsidian-review

case "${1:-}" in
  run|list)
    MODE="$1"
    ;;
  test)
    shift
    [ -n "${SD_ACCEPTANCE_PACK:-}" ] || exec sh "$DIR/../lib/hand-run.sh" obsidian-review "$@"
    export SD_PACK_ROOT="$SD_ACCEPTANCE_PACK" PYTHONPATH="$SD_ACCEPTANCE_PACK/lib${PYTHONPATH:+:$PYTHONPATH}"
    exec "${PYTHON:-python3}" -m unittest discover -s "$DIR/tests" -t "$DIR" "$@"
    ;;
  -h|--help|help)
    cat <<'HELPEOF'
usage: obsidian-review.sh run|list|test

  list  print every row waiting on a decision, per queue; prints
        nothing when all queues are empty
  run   list, and when anything is waiting file the digest as the day's
        `Review Queue` brief (`sd reports brief add`), shown on the
        dashboard's Today (what the obsidian-review-daily cron job runs);
        exits 1 when the base rows cannot be read or the brief could not
        be filed.
  test  run the unittest suite in tests/, offline

queues, read from the workflow database's base rows (`sd_db.records`), and
the stage that waits on a decision; each card's Open link is the row on
the dashboard's Tasks page, where its stage moves:

  Blog Ideas       sdw.blog-idea      stage inbox
  Skill Proposals  sdw.skill-proposal stage proposed
  Tips and Tricks  sdw.tip            stage inbox
                   (tips already `ready` are counted in the footer)
  Topics           sdw.topic          stage candidate
  Market Watch     sdw.market         stage candidate

environment:
  SD_PACK_ROOT         the command pack checkout whose lib/ holds sd_db
                       (default: ~/repos/platypeeps/sd-workflow)
  OBSIDIAN_REVIEW_TODAY  YYYY-MM-DD the digest counts row ages from
                       (default: today); the test suite pins it
HELPEOF
    exit 0
    ;;
  *)
    echo "usage: $(basename "$0") run|list|test" >&2
    exit 1
    ;;
esac

TMPD=$(mktemp -d)
trap 'rm -rf "$TMPD"' EXIT INT TERM

body=$(PACK_LIB="$PACK_LIB" BRIEF_DIR="$TMPD" python3 <<'PYEOF'
import datetime, os, pathlib, sys

# OBSIDIAN_REVIEW_TODAY pins the day ages are counted from. Unset is the
# real date. The suite pins it because the fixture's added dates and this
# script's "today" come from two processes: a run that crosses midnight saw
# every age one day older than the golden (runs 35935415274, 35935854678).
_pinned = os.environ.get("OBSIDIAN_REVIEW_TODAY", "")
today = (datetime.date.fromisoformat(_pinned) if _pinned
         else datetime.date.today())

# base kind -> (section title, the stage that waits on a decision). The kind
# is the `sdw` plugin's; its rows are `sd_db.records` rows (pack sd:3973).
QUEUES = [
    ("blog-idea", "Blog Ideas", "inbox"),
    ("skill-proposal", "Skill Proposals", "proposed"),
    ("tip", "Tips and Tricks", "inbox"),
    ("topic", "Topics", "candidate"),
    ("market", "Market Watch", "candidate"),
]


def base_rows():
    """{kind: rows} for every queue, from the workflow database.

    A database or library that cannot answer stops the run: an empty read
    would file "all decision queues empty", a negative the run never saw.
    """
    sys.path.insert(0, os.environ["PACK_LIB"])
    try:
        from sd_db import records
        from sd_db.database import connect
        connection = connect(write=False)
        try:
            return {kind: records.list_rows(connection, kind) for kind, _, _ in QUEUES}
        finally:
            connection.close()
    except Exception as error:
        sys.exit("obsidian-review.sh: the base rows could not be read, so nothing "
                 "is known about the queues: %s" % error)


def text(value):
    return "" if value is None else str(value)


lines, sections, total = [], [], 0
ready_tips = 0
queues = []
rows = base_rows()
for kind, title, decide in QUEUES:
    items = []
    for row in rows[kind]:
        if kind == "tip" and row["stage"] == "ready":
            ready_tips += 1
        if row["stage"] != decide:
            continue
        fields = row["fields"]
        created = text(fields.get("dateCreated"))[:10]
        try:
            age = (today - datetime.date.fromisoformat(created)).days
        except ValueError:
            age = None
        items.append((row["title"], text(fields.get("description")), text(fields.get("score")),
                      created, age, row["id"]))
    if not items:
        continue
    total += len(items)
    # Highest-scored first; cap the cards so a backlog (Blog Ideas sits at
    # 50+) doesn't produce an unscrollable brief. The count above the cap
    # is stated, never hidden.
    def rank(it):
        try:
            return -float(it[2])
        except ValueError:
            return 0.0
    items.sort(key=rank)
    shown, rest = items[:12], len(items) - 12
    queues.append((kind, title, len(items), shown, rest))

for kind, title, count, shown, rest in queues:
    lines.append(f"{title}: {count} awaiting a decision")
    cards = []
    for stem, desc, score, created, age, item in shown:
        lines.append(f"- {stem}" + (f" (score {score})" if score else ""))
        meta = " · ".join(x for x in (
            f"score {score}" if score else "",
            (f"added {created}" + (f" ({age}d ago)" if age else ""))
            if created else "") if x)
        # The dashboard opens an item at /tasks?row=<id> (sd:3526); its stage moves there.
        cards.append(f"- **{stem}**" + (f" · {desc}" if desc else "")
                     + (f" · {meta}" if meta else "") + f" · [\u2197 Open](/tasks?row={item})")
    if rest > 0:
        cards.append(f"- … and {rest} more on Tasks")
    sections.append(f"## {title} ({count})\n\n" + "\n".join(cards))

if total == 0:
    raise SystemExit(0)

footer = ("Open a card to move its stage on Tasks. The nightly routines act on what you accept."
          + (f" {ready_tips} tip(s) are `ready` and wait for your final call." if ready_tips else ""))
# The brief's stem is `<day> - <Series>`, the name `sd reports brief add` files it under (sd:3459).
brief = pathlib.Path(os.environ["BRIEF_DIR"]) / f"{today.isoformat()} - Review Queue.md"
brief.write_text("---\njob: obsidian-review-daily\n---\n\n"
                 f"**{total}** item(s) across {len(sections)} queue(s) wait for a decision.\n\n"
                 + "\n\n".join(sections) + "\n\n" + footer + "\n")
print(f"{total} awaiting decisions")
print("\n".join(lines))
PYEOF
)

if [ -z "$body" ]; then
  echo "all decision queues empty"
  exit 0
fi

printf '%s\n' "$body"

if [ "$MODE" = "list" ]; then
  exit 0
fi

# The digest is a brief in the workflow database, shown on the dashboard's
# Today (operator ruling 2026-10-17), not a mail. A rerun the same day
# replaces that day's brief.
for brief in "$TMPD"/*.md; do :; done
if sd reports brief add --belongs-to "$(cd "$DIR/.." && pwd)" --replace "$brief"; then
  echo "brief filed"
  exit 0
fi
echo "brief NOT filed — exiting 1 so the run's report needs attention" >&2
exit 1
