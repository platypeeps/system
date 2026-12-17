#!/bin/sh
# Nightly brew health: run brew doctor, fix what is safe to fix without a
# human (broken symlinks, stale downloads, unlinked kegs that still have a
# formula), and print a summary of anything that needs a decision
# (deprecated formulae/casks, untrusted taps, orphaned kegs, ...) with an
# SD_REPORT_ATTENTION line, so the run's report reaches Reports and Today.
# Usage: brew-doctor.sh run
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
. "$DIR/../lib/bounded.sh"
. "$DIR/../lib/brew_unlinked.sh"
. "$DIR/../lib/brew_python.sh"

case "${1:-}" in
  run)
    ;;
  -h|--help|help)
    cat <<'HELPEOF'
usage: brew-doctor.sh run

  run   brew doctor, then:
          auto-fix (never touches trust or installs):
            - broken symlinks / stale files  -> brew cleanup --prune=all
            - unlinked kegs with a formula   -> brew link (never --overwrite)
              but rust beside rustup, which machine-setup unlinks
          report-only, printed as a summary when present, with an
          SD_REPORT_ATTENTION line so the run's report reaches Reports and
          Today:
            - disabled formulae and casks, and deprecated ones whose
              disable date is within 30 days or unknown
            - untrusted taps (trusting is a security decision)
            - kegs with no formula, and anything else brew doctor raises
        Exits 0; nothing is mailed.
HELPEOF
    exit 0
    ;;
  *)
    echo "usage: $(basename "$0") run" >&2
    exit 1
    ;;
esac

command -v brew >/dev/null 2>&1 || { echo "brew missing" >&2; exit 1; }

# Each brew call runs under a bound: on a night macOS stops answering
# permission checks, brew hangs (sd:2660, sd:3536). Its step line goes to fd 3,
# the job log, and not into the output this reads.
exec 3>&2
# shellcheck disable=SC2034 # read by st_step in lib/bounded.sh
ST_STEP_FD3=1

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT INT TERM

# brew doctor exits 1 on a warning. Any other failure, a timeout (124) or a
# signal among them, is no answer even after a partial warning, and a failure
# with no warning is no clean bill: neither may drive a fix (sd:3536).
doctor_answered() { # rc, output
  [ "$1" -eq 0 ] || { [ "$1" -eq 1 ] && grep -q '^Warning:' "$2"; }
}

d_rc=0
st_step 600 brew doctor < /dev/null > "$tmp/raw" 2>&1 || d_rc=$?
# A failed step names itself on stderr too, so in this capture; it is not brew's.
grep -v '^\[step ' "$tmp/raw" > "$tmp/doctor1" || :
if ! doctor_answered "$d_rc" "$tmp/doctor1"; then
  cat "$tmp/doctor1"
  echo "brew doctor FAILED (exit $d_rc)" >&2
  exit 1
fi
st_drop_platform_warning "$tmp/doctor1" > "$tmp/kept1"
mv "$tmp/kept1" "$tmp/doctor1"
# machine-setup unlinks a rust formula another formula needs, so rustup's
# cargo wins the PATH (sd:10274): beside rustup, an unlinked rust is on
# purpose, neither linked nor reported (sd:10334). A list that did not
# answer is no rustup.
on_purpose=""
if st_unlinked_kegs "$tmp/doctor1" | grep -qx rust &&
   st_step 60 brew list --formula rustup < /dev/null >/dev/null 2>&1; then
  on_purpose=rust
  echo "skip: rust is unlinked on purpose; rustup owns cargo"
  st_drop_unlinked_keg rust "$tmp/doctor1" > "$tmp/kept1"
  mv "$tmp/kept1" "$tmp/doctor1"
fi
if ! grep -q '^Warning:' "$tmp/doctor1"; then
  echo "brew doctor: clean"
  exit 0
fi

fixed=""

# --- auto-fixes (no security decisions, no installs, no removals) ---------

if grep -q 'Broken symlinks were found\|stale' "$tmp/doctor1" && st_keep_running_python; then
  echo "autofix: brew cleanup --prune=all"
  st_step 1800 brew cleanup --prune=all < /dev/null >/dev/null 2>&1 || true
  fixed="$fixed- brew cleanup --prune=all (broken symlinks / stale files)
"
fi

# Unlinked kegs: only link ones brew still has a formula for, and never
# --overwrite — an orphaned formula keg once clobbered a cask's binary here.
if grep -q 'You have unlinked kegs' "$tmp/doctor1"; then
  st_unlinked_kegs "$tmp/doctor1" > "$tmp/unlinked"
  while IFS= read -r keg; do
    [ -n "$keg" ] || continue
    # 1 is no formula; a timeout or a signal is no answer, not an orphan.
    i_rc=0
    st_step 120 brew info --formula "$keg" < /dev/null >/dev/null 2>&1 || i_rc=$?
    if [ "$i_rc" -eq 124 ] || [ "$i_rc" -gt 128 ]; then
      echo "skip: brew info $keg did not answer (exit $i_rc)"
    elif [ "$i_rc" -eq 0 ]; then
      if st_step 300 brew link "$keg" < /dev/null >/dev/null 2>&1; then
        echo "autofix: brew link $keg"
        fixed="$fixed- brew link $keg
"
      else
        echo "skip: brew link $keg failed (conflict — needs a human)"
      fi
    else
      echo "skip: $keg has no formula (orphan — reported)"
    fi
  done < "$tmp/unlinked"
fi

# --- re-check and report ---------------------------------------------------

d_rc=0
st_step 600 brew doctor < /dev/null > "$tmp/raw" 2>&1 || d_rc=$?
grep -v '^\[step ' "$tmp/raw" > "$tmp/doctor2" || :
if ! doctor_answered "$d_rc" "$tmp/doctor2"; then
  cat "$tmp/doctor2"
  echo "brew doctor re-check FAILED (exit $d_rc)" >&2
  exit 1
fi
st_drop_platform_warning "$tmp/doctor2" > "$tmp/kept2"
mv "$tmp/kept2" "$tmp/doctor2"
if [ -n "$on_purpose" ]; then
  st_drop_unlinked_keg "$on_purpose" "$tmp/doctor2" > "$tmp/kept2"
  mv "$tmp/kept2" "$tmp/doctor2"
fi

# Deprecations: doctor lists a deprecated formula or cask every night from the
# day brew deprecates it, often a year before its disable date (sd:6795).
# Drop one whose disable date is more than DISABLE_DAYS away; keep a disabled
# one, one with no date, and all of them when brew info does not answer.
DISABLE_DAYS=30
for kind in formulae casks; do
  flag=--formula; [ "$kind" = formulae ] || flag=--cask
  names=$(sed -n "/^Warning: Some installed $kind are deprecated or disabled/,/^Warning:/p" "$tmp/doctor2" |
    sed 1d | grep '^  [^ ]' | tr -d ' ' || :)
  [ -n "$names" ] || continue
  # shellcheck disable=SC2086 # one argument per name
  st_step 120 brew info --json=v2 "$flag" $names < /dev/null > "$tmp/info" 2>/dev/null || continue
  far=$(python3 -c '
import datetime, json, sys
info = json.load(open(sys.argv[1]))
limit = datetime.date.today() + datetime.timedelta(days=int(sys.argv[2]))
for it in info.get("formulae", []) + info.get("casks", []):
    d = it.get("disable_date")
    if not it.get("disabled") and d and datetime.date.fromisoformat(d) > limit:
        print(it.get("name") or it.get("token"))
' "$tmp/info" "$DISABLE_DAYS" 2>/dev/null) || continue
  # Drop the far names, and the warning itself when it lists none left.
  awk -v k="$kind" -v far=" $(printf "%s" "$far" | tr "\n" " ") " '
    function flush() { if (kept) printf "%s", buf; buf = ""; inblk = 0 }
    /^Warning:/ { flush(); inblk = index($0, "Some installed " k " are deprecated or disabled") > 0 }
    !inblk { print; next }
    /^  [^ ]/ { n = $0; gsub(/ /, "", n); if (index(far, " " n " ")) next; kept = 1 }
    /^Warning:/ { kept = 0 }
    { buf = buf $0 "\n" }
    END { flush() }' "$tmp/doctor2" > "$tmp/kept2"
  mv "$tmp/kept2" "$tmp/doctor2"
done
if ! grep -q '^Warning:' "$tmp/doctor2"; then
  echo "brew doctor: clean after auto-fixes"
  exit 0
fi

echo "brew doctor nightly report — $(date '+%Y-%m-%d %H:%M') on $(hostname -s)"
echo
if [ -n "$fixed" ]; then
  echo "Auto-fixed:"
  printf '%s' "$fixed"
  echo
fi
echo "Needs a decision:"
echo
cat "$tmp/doctor2"
# One line per warning, its first line and a checksum of its prose, and one
# per item it lists (an indented line), not the date: a warning whose prose
# changed is a new finding, and one item fixed leaves a subset. The ingest's
# reason is the run's set of lines: the same set folds into the open report, a
# smaller one folds into it too (pack sd:4658), and a new warning opens its own
# report and closes the older one on this host, with the exceptions
# local-cron-jobs/README.md names (pack sd:4641). The host stays in each line,
# as every host files under the one job name.
awk -v d="$tmp" '/^Warning:/ { n++ } n { print > (d "/warning." n) }' "$tmp/doctor2"
i=1
while [ -f "$tmp/warning.$i" ]; do
  echo "$(head -1 "$tmp/warning.$i") [$(grep -v '^[[:space:]]' "$tmp/warning.$i" | cksum | cut -d' ' -f1)]"
  awk 'NR == 1 { w = $0; next } /^[[:space:]]+[^[:space:]]/ { sub(/^[[:space:]]+/, ""); print w ": " $0 }' "$tmp/warning.$i"
  i=$((i + 1))
done | awk -v p="SD_REPORT_ATTENTION: brew doctor on $(hostname -s): " '!seen[$0]++ { print p $0 }'
