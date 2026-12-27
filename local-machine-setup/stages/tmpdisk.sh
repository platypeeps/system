# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the tmpdisk stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# One line per disk image: device, sectors, mount point or `-`, its
# APFS volume or `-`, and its helper's pid or `-`. An image from a file prints `file` as its sectors,
# so it is never the RAM disk. An APFS erase makes a synthesized
# container and volume that hdiutil lists under the ram:// image; the
# volume, not the device, is what `diskutil mount` takes. The device is
# the entity whose content hint is neither: a reused low number can make
# the container's name the shorter one (sd:7636).
tmpdisk_images() {
  td_plist=$(bound_step 60 hdiutil info -plist) || return 1
  printf '%s' "$td_plist" | python3 -c '
import plistlib, sys
APFS_CONTAINER = "EF57347C-0000-11AA-AA11-00306543ECAC"
APFS_VOLUME = "41504653-0000-11AA-AA11-00306543ECAC"
for image in plistlib.loads(sys.stdin.buffer.read()).get("images", []):
    path = image.get("image-path", "")
    sectors = path[len("ram://"):] if path.startswith("ram://") else "file"
    entities = image.get("system-entities", [])
    devs = sorted((e.get("dev-entry", "") for e in entities
                   if e.get("content-hint") not in (APFS_CONTAINER, APFS_VOLUME)), key=len)
    mounts = [e["mount-point"] for e in entities if e.get("mount-point")]
    volumes = sorted((e for e in entities if e.get("content-hint") == APFS_VOLUME),
                     key=lambda e: not e.get("mount-point"))
    if devs:
        pid = image.get("hdid-pid")
        print(devs[0], sectors, mounts[0] if mounts else "-",
              volumes[0].get("dev-entry") or "-" if volumes else "-",
              pid if isinstance(pid, int) and pid > 0 else "-", sep="\t")
'
}

# One bounded step, its output dropped; a failure prints FAILED.
tmpdisk_step() { # seconds, command...
  td_secs=$1
  shift
  bound_step "$td_secs" "$@" >/dev/null || { td_rc=$?; note_failure "$*" "$td_rc"; return "$td_rc"; }
}

# Takes the lock, or says why not. Only a lock that names a pid that is
# gone is removed; one with no readable pid stays for the operator.
tmpdisk_lock() {
  mkdir -p "$STATE_DIR" || { note_failure "mkdir $STATE_DIR" 1; return 1; }
  # `ln -s` into a folder at that path would make a link inside it.
  if [ ! -d "$TMPDISK_LOCK" ] || [ -L "$TMPDISK_LOCK" ]; then
    ln -s "$$" "$TMPDISK_LOCK" 2>/dev/null && return 0
  fi
  td_holder=$(readlink "$TMPDISK_LOCK" 2>/dev/null || :)
  case $td_holder in
    ''|*[!0-9]*)
      echo "  SKIP    $TMPDISK_LOCK names no pid; remove it once no run holds it"
      return 1 ;;
  esac
  if kill -0 "$td_holder" 2>/dev/null; then
    echo "  SKIP    another run (pid $td_holder) holds $TMPDISK_LOCK"
    return 1
  fi
  # Moved aside, not removed: a contender may have cleared the dead lock
  # and taken its own since the read above. The moved link names whose
  # lock it was; a live one goes back, or stays beside it for the operator.
  mv "$TMPDISK_LOCK" "$TMPDISK_LOCK.$$" 2>/dev/null || { echo "  SKIP    another run took $TMPDISK_LOCK"; return 1; }
  td_moved=$(readlink "$TMPDISK_LOCK.$$" 2>/dev/null || :)
  if [ "$td_moved" != "$td_holder" ]; then
    mv -n "$TMPDISK_LOCK.$$" "$TMPDISK_LOCK" 2>/dev/null || :
    echo "  SKIP    another run (pid $td_moved) took $TMPDISK_LOCK"
    return 1
  fi
  rm -f "$TMPDISK_LOCK.$$"
  ln -s "$$" "$TMPDISK_LOCK" 2>/dev/null && return 0
  echo "  SKIP    another run took $TMPDISK_LOCK"
  return 1
}

# Writes the ready mark new: through a link, `>` empties the link's target.
tmpdisk_mark() { # mount
  rm -f "$1/.tmpdisk-ready" && : > "$1/.tmpdisk-ready"
}

# Writes the markers, mounts again so FSEvents and Spotlight read them,
# then marks the volume ready. A busy volume fails
# the unmount and stays as it was; the next run tries again.
tmpdisk_remount() { # mount, APFS volume device
  # A recycle stopped after it closed the root left it without write bits.
  { chmod ug+w "$1" && mkdir -p "$1/.fseventsd" && : > "$1/.fseventsd/no_log" && : > "$1/.metadata_never_index"; } ||
    { note_failure "write the markers in $1" 1; return 1; }
  tmpdisk_step 60 diskutil unmount "$1" || return 1
  tmpdisk_step 60 diskutil mount "$2" || return 1
  for td_marker in $TMPDISK_MARKERS; do
    [ -f "$1/$td_marker" ] || { note_failure "diskutil mount $2 did not mount it at $1" 1; return 1; }
  done
  tmpdisk_mark "$1" || { note_failure "mark $1 ready" 1; return 1; }
}

tmpdisk_create() { # mount, sectors
  td_out=$(bound_step 60 hdiutil attach -nomount "ram://$2") ||
    { td_rc=$?; note_failure "hdiutil attach -nomount ram://$2" "$td_rc"; return 1; }
  td_dev=$(printf '%s\n' "$td_out" | awk 'NR == 1 { print $1 }')
  case $td_dev in
    /dev/disk[0-9]*) ;;
    *) note_failure "hdiutil attach -nomount ram://$2 named no device" 1; return 1 ;;
  esac
  # The one detach: the device this run attached, whose erase failed.
  td_erased=1
  tmpdisk_step 120 diskutil erasevolume APFS "$TMPDISK_NAME" "$td_dev" || td_erased=0
  if [ "$td_erased" -eq 1 ] && [ ! -d "$1" ]; then
    note_failure "diskutil erasevolume did not mount $td_dev at $1" 1
    td_erased=0
  fi
  if [ "$td_erased" -eq 0 ]; then
    tmpdisk_step 60 hdiutil detach "$td_dev" || :
    return 1
  fi
  # A failed read leaves the disk unmarked; the next run finishes it.
  if ! td_images=$(tmpdisk_images); then
    note_failure "hdiutil info -plist: the volume on $td_dev is unknown" 1
    return 1
  fi
  td_vol=$(printf '%s\n' "$td_images" | awk -F '\t' -v d="$td_dev" '$1 == d { print $4 }')
  case $td_vol in
    /dev/disk*) ;;
    *) note_failure "hdiutil info -plist lists no APFS volume on $td_dev after its erase" 1; return 1 ;;
  esac
  tmpdisk_remount "$1" "$td_vol" || return 1
  echo "  created $1 — RAM disk $td_dev, $TMPDISK_MB MiB, FSEvents log and Spotlight off"
}

# MiB the helper holds beyond what the disk's files use; empty when a
# read fails, so an unknown size never makes the disk again. Its physical
# footprint counts pages swapped or compressed away, which RSS misses
# (sd:13056); RSS stands in only when footprint gives no number.
tmpdisk_freed() { # mount, helper pid
  case $2 in ''|*[!0-9]*) return 0 ;; esac
  td_rss=$(bound_step 30 footprint -f bytes --noCategories -p "$2" 2>/dev/null |
    awk '$1 == "phys_footprint:" && $3 == "B" && $2 ~ /^[0-9]+$/ { print int($2 / 1024); exit }') || td_rss=
  case $td_rss in
    ''|*[!0-9]*) td_rss=$(ps -o rss= -p "$2" 2>/dev/null | tr -d ' ') || return 0 ;;
  esac
  td_used=$(df -Pk "$1" 2>/dev/null | awk 'NR == 2 { print $3 }') || return 0
  case $td_rss in ''|*[!0-9]*) return 0 ;; esac
  case $td_used in ''|*[!0-9]*) return 0 ;; esac
  echo $(((td_rss - td_used) / 1024))
}

# True while the disk holds any entry but the stage's own markers, or
# its root cannot be read. A glob, not ls: ls hides dot names, and a
# name with a newline would split into lines that look like markers.
tmpdisk_in_use() { # mount
  [ -r "$1" ] && [ -x "$1" ] || return 0
  for td_entry in "$1"/* "$1"/.[!.]* "$1"/..?*; do
    [ -e "$td_entry" ] || [ -L "$td_entry" ] || continue
    case ${td_entry##*/} in
      .fseventsd|.metadata_never_index|.tmpdisk-ready) ;;
      *) return 0 ;;
    esac
  done
  return 1
}

# Puts back the traps tmpdisk_recycle found.
tmpdisk_untrap() {
  trap - HUP INT TERM
  eval "$td_traps"
}

# Gives the root its write bits and the ready mark back.
tmpdisk_reopen() { # mount
  chmod ug+w "$1" && tmpdisk_mark "$1" || { note_failure "mark $1 ready again" 1; return 1; }
}

# Names who holds the disk, one line; empty when lsof names none. Read
# at once: the folders they hold may be gone by a later look (sd:13712).
tmpdisk_who() { # mount
  bound_step 30 lsof -F pcn +f -- "$1" 2>/dev/null | python3 "$ROOT/lib/reclaim.py" holders "$1" 2>/dev/null || :
}

# A reclaim that could not run though no gate or build ran: drift
# (sd:13477). Not a failed run: the disk stays good and keeps its key,
# and a nonzero exit pages the operator as data at risk. The attention
# line opens the job's report on Today instead, as the later status pass
# sees only a disk to reclaim (lane and lead reviews of build 3515).
tmpdisk_unreclaimed() { # what
  echo "  DIFFERS $1"
  echo "SD_REPORT_ATTENTION: sd-tmp reclaim on $(hostname -s): did not run: $1"
}

# Entries on the disk before the mark goes, or after its root closed:
# when a process holds a file
# under each one, they are consumers, such as a test run, and a SKIP; an
# entry no process holds is left behind, and drift, whatever else is
# open on the disk: a holder of the root or the markers proves nothing
# (review of build 4239). A failed lsof holds nothing, so it reports.
# Either way the disk gets its mark back.
tmpdisk_entry() { # mount, what
  tmpdisk_reopen "$1" || return 1
  td_lsof=$(bound_step 30 lsof -F pcn +f -- "$1" 2>/dev/null) || :
  td_unheld=$(printf '%s\n' "$td_lsof" | python3 "$ROOT/lib/reclaim.py" unheld "$1" 2>/dev/null) ||
    td_unheld="(lib/reclaim.py unheld did not answer)"
  if [ -z "$td_unheld" ]; then
    td_who=$(printf '%s\n' "$td_lsof" | python3 "$ROOT/lib/reclaim.py" holders "$1" 2>/dev/null) || :
    echo "  SKIP    $1: in use by ${td_who:-its holders}; the next run reclaims it"
    return 0
  fi
  # Its own line: the attention text stays the same from night to night.
  echo "  --      not held by any process: $td_unheld"
  tmpdisk_unreclaimed "$2"
}

# Makes the disk again to give its freed pages back (sd:10992), only while
# no gate or build runs, else SKIP: no wait, no report; the next run tries
# again (sd:14456). lib/reclaim.py reads any exit but 0 as busy. After the
# grace the root loses its write bits, so a consumer that read the mark
# but made no folder yet cannot make one on a disk about to go; one that
# did is seen by the last look, just before the detach. A stop in the
# grace gives the mark back and frees the lock: a caller's bound (a cron
# limit, Ctrl-C) sends TERM, and the disk keeps serving consumers. A KILL
# leaves no mark, and the next run's remount writes it again.
tmpdisk_recycle() { # mount, device, sectors
  if ! td_busy=$(python3 "$ROOT/lib/reclaim.py" idle < /dev/null); then
    echo "  SKIP    $1: ${td_busy:-the busy check failed}; the next run reclaims it"
    return 0
  fi
  # Looked at before the mark goes, so an entry seen after the grace
  # was made in it.
  if tmpdisk_in_use "$1"; then
    tmpdisk_entry "$1" "$1 holds an entry the stage did not write; the next run makes it again"
    return
  fi
  td_traps=$(trap)
  td_stop_mnt=$1
  trap 'tmpdisk_reopen "$td_stop_mnt"; rm -f "$TMPDISK_LOCK"; exit 129' HUP
  trap 'tmpdisk_reopen "$td_stop_mnt"; rm -f "$TMPDISK_LOCK"; exit 130' INT
  trap 'tmpdisk_reopen "$td_stop_mnt"; rm -f "$TMPDISK_LOCK"; exit 143' TERM
  rm -f "$1/.tmpdisk-ready" || { note_failure "remove $1/.tmpdisk-ready" 1; tmpdisk_untrap; return 1; }
  sleep "$TMPDISK_GRACE"
  tmpdisk_untrap
  # A consumer that read the mark made its folder in the grace: busy, as
  # a running gate is, though it holds no file yet. As a finding, each
  # hourly run that met a test start opened an alert (sd:15884).
  if tmpdisk_in_use "$1"; then
    tmpdisk_reopen "$1" || return 1
    echo "  SKIP    $1: a consumer made its folder during the grace; the next run reclaims it"
    return 0
  fi
  # Unmarked and closed from here: a stop leaves a disk the next run's
  # remount opens and marks again.
  chmod a-w "$1" || { note_failure "close $1 to new folders" 1; tmpdisk_reopen "$1" || :; return 1; }
  if ! td_now=$(tmpdisk_images); then
    note_failure "hdiutil info -plist: the RAM disk's state is unknown" 1
    return 1
  fi
  td_same=$(printf '%s\n' "$td_now" | awk -F '\t' -v m="$1" -v d="$2" -v s="$3" '$1 == d && $2 == s && $3 == m')
  if [ -z "$td_same" ]; then
    note_failure "$2 is no longer the RAM disk at $1" 1
    return 1
  fi
  if tmpdisk_in_use "$1"; then
    tmpdisk_entry "$1" "a consumer took $1 during the wait; the next run makes it again"
    return
  fi
  # Exit 16 is EBUSY: a process holds a file on the disk though no entry
  # shows, and the disk stays mounted and good. It failed the nightly and
  # unset sd.tmp_disk (sd:12754); the next run tries again instead.
  td_rc=0
  bound_step 60 hdiutil detach "$2" >/dev/null || td_rc=$?
  if [ "$td_rc" -eq 16 ] && [ -d "$1/.fseventsd" ]; then
    tmpdisk_reopen "$1" || return 1
    # The holders go on a line of their own: the report folds nights by
    # the attention text, so a pid or count in it opened a new report
    # each night (review of build 3623). A failed read names none.
    td_who=$(tmpdisk_who "$1")
    [ -z "$td_who" ] || echo "  --      holders of $1: $td_who"
    tmpdisk_unreclaimed "$1 is busy: hdiutil detach $2 exited 16; the next run makes it again; holders: lsof +f -- $1"
    return 0
  fi
  if [ "$td_rc" -ne 0 ]; then
    note_failure "hdiutil detach $2" "$td_rc"
    [ ! -d "$1/.fseventsd" ] || tmpdisk_reopen "$1" || :
    return 1
  fi
  tmpdisk_create "$1" "$3"
}

stage_tmpdisk() {
  echo "== tmpdisk"
  if [ -z "$TMPDISK_MB" ]; then
    echo "  --      off: MACHINE_SETUP_TMPDISK_MB is unset"
    # Off, the stage owns no disk: it takes back only its own mount
    # point, or the gate keeps a disk no run checks any more.
    tmpdisk_sd_key "" "$TMPDISK_VOLUMES/$TMPDISK_NAME" || :
    return 0
  fi
  case $TMPDISK_MB in
    *[!0-9]*|0*)
      echo "  DIFFERS MACHINE_SETUP_TMPDISK_MB='$TMPDISK_MB' is not a size in MiB; set a whole number such as 16384"
      tmpdisk_sd_key "" "$TMPDISK_VOLUMES/$TMPDISK_NAME" || :
      return 0 ;;
  esac
  # Dry runs too: a read while another run sits between two steps sees
  # its device as no one's.
  tmpdisk_lock || return 0
  TMPDISK_ACCEPTED=
  tmpdisk_locked || :
  rm -f "$TMPDISK_LOCK"
  if [ -n "$TMPDISK_ACCEPTED" ]; then
    tmpdisk_sd_key "$TMPDISK_VOLUMES/$TMPDISK_NAME" || :
  else
    # A rejected disk takes back only its own mount point: a path the
    # operator named for another disk stays (lead review of build 2878).
    tmpdisk_sd_key "" "$TMPDISK_VOLUMES/$TMPDISK_NAME" || :
  fi
}

# The pack's gate takes the disk only at the path sd.tmp_disk names, and
# only while it is mounted with .tmpdisk-ready (pack sd:11263): unset, the
# gate runs without it. The stage names its mount point there only when
# this run accepted the disk (ok, or made, mounted or recycled), and
# unsets it otherwise: a disk of another size, unknown file system or
# unreadable state may still hold an old ready mark (sd:11637). An empty
# mount point means unset. Only a read that answers "not set" counts as
# unset. Every exit of the stage but a held lock settles the key: the
# run that holds the lock does. With a second argument the key is unset
# only when it names that path; a path for another disk is left without
# a line.
tmpdisk_sd_key() { # mount point, or "" for unset; [only this value]
  tk_sd="$SD_PACK_ROOT/bin/sd"
  # No pack, no gate to tell: the repos stage clones it.
  [ -x "$tk_sd" ] || return 0
  tk_err=$(mktemp) || { note_failure "mktemp for sd config get sd.tmp_disk" 1; return 1; }
  tk_rc=0
  tk_have=$(bound_step 30 "$tk_sd" config get sd.tmp_disk 2>"$tk_err" </dev/null) || tk_rc=$?
  if [ "$tk_rc" -ne 0 ]; then
    if grep -qF "sd.tmp_disk is not set" "$tk_err"; then
      tk_have=
    else
      note_failure "sd config get sd.tmp_disk: $(head -1 "$tk_err")" "$tk_rc"
      rm -f "$tk_err"
      return 1
    fi
  fi
  rm -f "$tk_err"
  [ -z "${2:-}" ] || [ -z "$tk_have" ] || [ "$tk_have" = "$2" ] || return 0
  if [ "$tk_have" = "$1" ]; then
    echo "  ok      sd setting sd.tmp_disk=${1:-unset}"
  elif [ -z "$1" ]; then
    echo "  DIFFERS sd setting sd.tmp_disk is $tk_have, want unset: the gate keeps \$TMPDIR until the disk is right"
    run bound_step 30 "$tk_sd" config unset sd.tmp_disk
  else
    echo "  DIFFERS sd setting sd.tmp_disk is ${tk_have:-unset}, want $1"
    run bound_step 30 "$tk_sd" config set sd.tmp_disk "$1"
  fi
}

# Everything below runs under the lock.
tmpdisk_locked() {
  td_mnt="$TMPDISK_VOLUMES/$TMPDISK_NAME"
  td_sectors=$((TMPDISK_MB * 2048))
  # A failed read is unknown, not an absent disk: making one then could
  # stack a second volume beside a live one.
  if ! td_images=$(tmpdisk_images); then
    note_failure "hdiutil info -plist: the RAM disk's state is unknown" 1
    return 1
  fi
  td_at=$(printf '%s\n' "$td_images" | awk -F '\t' -v m="$td_mnt" '$3 == m')
  td_action=none
  td_unmounted=$(printf '%s\n' "$td_images" | awk -F '\t' '$2 != "file" && $3 == "-" { print $1 }')
  for td_other in $td_unmounted; do
    echo "  --      $td_other: an unmounted RAM disk; left alone; detach it by hand: hdiutil detach $td_other"
  done
  if [ -n "$td_at" ]; then
    td_dev=$(printf '%s\n' "$td_at" | cut -f1)
    td_have=$(printf '%s\n' "$td_at" | cut -f2)
    td_vol=$(printf '%s\n' "$td_at" | cut -f4)
    td_pid=$(printf '%s\n' "$td_at" | cut -f5)
    if [ "$td_have" = file ]; then
      echo "  DIFFERS $td_mnt exists and is not a RAM disk; move it away, then rerun"
      return 0
    fi
    # Before the size check: a ready disk of any size with no APFS volume
    # loses its mark. No volume entity is not proof of HFS+ (sd:7645).
    if [ "$td_vol" = - ]; then
      echo "  DIFFERS $td_mnt: hdiutil info lists no APFS volume on $td_dev, so its file system is unknown, and HFS+ mtimes hide changes from tests; detach it while no gate runs ('hdiutil detach $td_dev'), then rerun"
      [ -f "$td_mnt/.tmpdisk-ready" ] || return 0
      if [ "$APPLY" -ne 1 ]; then
        say "remove $td_mnt/.tmpdisk-ready so consumers keep \$TMPDIR"
        return 0
      fi
      rm -f "$td_mnt/.tmpdisk-ready" || { note_failure "remove $td_mnt/.tmpdisk-ready" 1; return 1; }
      echo "  removed $td_mnt/.tmpdisk-ready: consumers keep \$TMPDIR"
      return 0
    fi
    if [ "$td_have" != "$td_sectors" ]; then
      echo "  DIFFERS $td_mnt is $((td_have / 2048)) MiB, MACHINE_SETUP_TMPDISK_MB wants $TMPDISK_MB; detach it while no gate runs ('hdiutil detach $td_dev'), then rerun"
      return 0
    fi
    td_lack=""
    for td_marker in $TMPDISK_MARKERS; do
      [ -f "$td_mnt/$td_marker" ] || td_lack="$td_lack $td_marker"
    done
    td_action=remount
    if [ -n "$td_lack" ]; then
      echo "  DIFFERS $td_mnt lacks$td_lack; the stage writes them and mounts it again"
    elif [ ! -f "$td_mnt/.tmpdisk-ready" ]; then
      echo "  DIFFERS $td_mnt has not been mounted since its markers were written; the stage mounts it again"
    else
      td_action=none
      td_freed=$(tmpdisk_freed "$td_mnt" "$td_pid")
      if [ -n "$td_freed" ] && [ "$td_freed" -gt $((TMPDISK_MB / 2)) ]; then
        # Routine: a RAM disk never returns freed pages, so a day of gates
        # fills its helper every night. Only a failed reclaim is drift
        # (operator ruling, sd:13477).
        echo "  ok      $td_mnt: its helper holds $td_freed MiB its files no longer use; the stage reclaims it: makes it again while no consumer folder is on it"
        td_action=recycle
      else
        echo "  ok      $td_mnt — RAM disk $td_dev, $TMPDISK_MB MiB, FSEvents log and Spotlight off"
      fi
    fi
  elif [ -e "$td_mnt" ]; then
    echo "  DIFFERS $td_mnt exists and is not a RAM disk; move it away, then rerun"
    return 0
  else
    # A stopped or failed run may have left it unmounted: a second disk
    # beside it would strand it, and the stage cannot prove it its own.
    td_same=$(printf '%s\n' "$td_images" | awk -F '\t' -v s="$td_sectors" '$2 == s && $3 == "-" { print $1; exit }')
    if [ -n "$td_same" ]; then
      echo "  DIFFERS $td_mnt is missing, and $td_same is an unmounted RAM disk of $TMPDISK_MB MiB; no second disk is made beside it: detach it by hand, then rerun"
      return 0
    fi
    echo "  MISSING $td_mnt — no RAM disk of $TMPDISK_MB MiB"
    td_action=create
  fi
  if [ "$APPLY" -ne 1 ]; then
    case $td_action in
      create)  say "hdiutil attach -nomount ram://$td_sectors; diskutil erasevolume APFS $TMPDISK_NAME <device>; markers; mount its volume again" ;;
      remount) say "write the markers in $td_mnt; diskutil unmount and mount it again" ;;
      recycle) say "unless a gate or build runs: remove $td_mnt/.tmpdisk-ready; look once for a consumer entry; hdiutil detach $td_dev; make it again" ;;
    esac
    TMPDISK_ACCEPTED=1
    return 0
  fi
  case $td_action in
    create)  tmpdisk_create "$td_mnt" "$td_sectors" || return 1 ;;
    remount)
      tmpdisk_remount "$td_mnt" "$td_vol" || return 1
      echo "  mounted $td_mnt again with its markers" ;;
    recycle) tmpdisk_recycle "$td_mnt" "$td_dev" "$td_sectors" || return 1 ;;
  esac
  # Only a disk of the configured size, on APFS, that this run left
  # mounted or ready reaches here; every other path returned above.
  TMPDISK_ACCEPTED=1
}
