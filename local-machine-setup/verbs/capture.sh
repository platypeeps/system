# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the capture verb. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# capture is the only verb that writes tracked files from machine state, so a
# stale checkout costs more here than anywhere else: the manifests it rewrites
# wholesale are exactly the ones another machine may have just changed. #141 and
# #142 were that accident twice — a session captured from a checkout older than
# the profiles it overwrote, and the hand-written notes in them went with it.
#
# The checkout is the one that holds the profile directory, when that is a git
# work tree; a profile directory under no version control has nothing to be
# behind. Fetches first, because the local upstream ref is as stale as the
# checkout that holds it. ConnectTimeout ends a fetch on a machine that cannot
# reach the remote early, and bound_step ends one that connects and stalls; when it fails, this says so and compares against the ref on
# disk rather than pretending the checkout is current.
profile_repo() {
  command -v git >/dev/null 2>&1 || return 0
  git -C "$PROFILE_DIR" rev-parse --show-toplevel 2>/dev/null || :
}

check_repo_current() {
  repo=$(profile_repo)
  [ -n "$repo" ] || return 0
  up=$(git -C "$repo" rev-parse --abbrev-ref '@{u}' 2>/dev/null || echo origin/main)
  if ! bound_step 120 env GIT_SSH_COMMAND="ssh -o ConnectTimeout=5" \
       git -C "$repo" fetch --quiet "${up%%/*}" 2>/dev/null; then
    echo "  --      could not reach ${up%%/*}; comparing against the ref on disk"
  fi
  git -C "$repo" rev-parse --verify --quiet "$up" >/dev/null 2>&1 || return 0
  behind=$(git -C "$repo" rev-list --count "HEAD..$up" 2>/dev/null || echo 0)
  [ "$behind" -gt 0 ] || return 0
  echo "  STALE   checkout is $behind commit(s) behind $up"
  git -C "$repo" log --oneline -10 "HEAD..$up" | sed 's/^/          /'
  if [ "$APPLY" -eq 1 ] && [ "$STALE_OK" -eq 0 ]; then
    echo
    echo "  refusing to write: capture rewrites the profile manifests, and those"
    echo "  commits may be what changed them."
    echo "  pull first:  git -C $repo pull --ff-only"
    echo "  or write anyway: machine-setup.sh capture --apply --stale-ok"
    exit 1
  fi
  echo "  (dry run — capture --apply would refuse until the checkout is current)"
}

# Capture regenerates a manifest from scratch, so hand-written prose in one is
# destroyed on the next run: #98 recorded in work.cron why four common cron jobs
# are absent from the work machine, and a later capture erased it. These two
# carry the leading comment block across. What survives is every comment line
# above the first entry, minus the generated header, which is reprinted. Notes
# further down, between entries, are not carried — once the entry list is
# regenerated there is nothing left to anchor them to. Durable notes that no
# machine can invalidate still belong in common.<kind>, which capture never
# writes.
carry_comments() { # existing-manifest, header-file
  [ -f "$1" ] || return 0
  awk '/^[[:space:]]*#/ || /^[[:space:]]*$/ { print; next } { exit }' "$1" \
    | grep -Fxv -f "$2" \
    | awk '/^[[:space:]]*$/ { blank = blank + 1; next }
           { while (blank-- > 0) print ""; blank = 0; print }'
}

# Reads the old manifest before truncating it, hence the temp file and the mv:
# a redirect onto the target would empty it before carry_comments could look.
# The entries a manifest declares: comments, blank lines and surrounding space
# removed, sorted. Same shape as common_manifest, but reads an arbitrary path
# rather than a kind under PROFILE_DIR.
manifest_entries() {
  [ -f "$1" ] || return 0
  sed -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' "$1" \
    | grep -v '^$' | sort
}

write_manifest() { # target, body-file, header-line...
  # <body>.declared, when there is one: names another list installs, each
  # with the file that declares it.
  wm_target="$1"; wm_body="$2"; wm_declared="$2.declared"; shift 2

  # A `!name` line is the operator's, not the machine's: capture keeps each
  # one first, and writes no entry it names back as wanted (sd:4853). A
  # formula still installed under a `!` line stays drift that status names;
  # the profile's own `<tap>/name` stays an entry.
  wm_neg=$(manifest_entries "$wm_target" | grep '^!' || :)
  if [ -n "$wm_neg" ]; then
    { printf '%s\n' "$wm_neg"
      drop_negated "$(printf '%s\n' "$wm_neg" | sed 's/^![[:space:]]*//')" exact < "$wm_body"
    } > "$wm_body.neg" || die "capture: cannot keep the ! lines of $wm_target; not written"
    wm_body="$wm_body.neg"
  fi

  # Additive mode refuses to write a manifest that lost an entry.
  #
  # Capture is a mirror: the roster is rebuilt from what is installed right
  # now, and write_manifest replaces the file wholesale. In the adding
  # direction that is a faithful log of a deliberate act -- you installed a
  # job, the roster records it. In the removing direction it is a silent
  # deletion from the declared configuration, and the causes are rarely
  # deliberate: a job uninstalled to debug something and not reinstalled, a
  # plist that failed to load after an OS upgrade, an agent unloaded by hand.
  # Rebuild the machine afterwards and the entry is simply not there. Absence
  # is the hardest thing to notice, and with an unattended commit there is no
  # diff anyone reads.
  #
  # So the two directions get different handling: additions write themselves,
  # removals stop and wait for a person. That is what makes an unattended
  # capture safe to commit -- not that it is careful, but that the direction
  # which can destroy something is the direction it will not go.
  #
  # An entry $wm_declared names destroys nothing once the file it gives is
  # committed and names it there: that is declared configuration too, so a
  # rebuild still has it (sd:15939). The rule is lost() in profile_commit.py,
  # which the job asks again before it commits.
  if [ "$ADDITIVE" -eq 1 ] && [ -f "$wm_target" ]; then
    wm_gone=$(python3 "$DIR/profile_commit.py" lost "$wm_target" "$wm_body" "$wm_declared") ||
      die "capture: cannot compare $wm_target with this machine; not written"
    if [ -n "$wm_gone" ]; then
      echo "    HELD    $(basename "$wm_target") — $(printf '%s\n' "$wm_gone" | wc -l | tr -d ' ') entry(s) would be removed:"
      printf '%s\n' "$wm_gone" | sed 's/^/              - /'
      echo "              not written. Re-run without --additive to accept, or"
      echo "              reinstall what went missing."
      ADDITIVE_HELD=$((ADDITIVE_HELD + 1))
      return 0
    fi
  fi

  # A roster that had entries is never written empty (sd:3106): capture read
  # "manifest: 0 label(s)" on a machine whose agents were all installed, and
  # the next update would have removed every one. An empty roster is a hand edit.
  # The kept `!` lines are no entry here: a body of those alone is empty.
  # Not under --additive: the check above held every loss, so a roster empty
  # here has each entry in $wm_declared.
  if [ "$ADDITIVE" -eq 0 ] \
      && [ -z "$(manifest_entries "$wm_body" | grep -v '^!' || :)" ] \
      && [ -n "$(manifest_entries "$wm_target" | grep -v '^!' || :)" ]; then
    echo "    REFUSED $(basename "$wm_target") — capture found no entries where it lists $(manifest_entries "$wm_target" | grep -vc '^!'); not written"
    ADDITIVE_HELD=$((ADDITIVE_HELD + 1))
    return 0
  fi
  wm_hdr="$wm_target.hdr.$$"; wm_new="$wm_target.new.$$"
  for wm_line in "$@"; do printf '%s\n' "$wm_line"; done > "$wm_hdr"
  {
    cat "$wm_hdr"
    carry_comments "$wm_target" "$wm_hdr"
    # no trailing blank on a manifest that has no entries at all
    if [ -s "$wm_body" ]; then echo; cat "$wm_body"; fi
  } > "$wm_new"
  rm -f "$wm_hdr"
  # Unchanged is not rewritten, so a nightly capture keeps no copy of it.
  if [ -f "$wm_target" ] && cmp -s "$wm_new" "$wm_target"; then
    rm -f "$wm_new"
    return 0
  fi
  capture_backup "$wm_target"
  # profile-autocapture.sh commits or undoes only what capture wrote, and
  # only while the file still holds these bytes (sd:13554). A hash git
  # cannot give is recorded as unknown, which matches no file.
  if [ -n "${MACHINE_SETUP_CAPTURE_LOG:-}" ]; then
    wm_hash=$(git hash-object --no-filters -- "$wm_new" 2>/dev/null) || wm_hash=unknown
    printf '%s\t%s\n' "$wm_hash" "$wm_target" >> "$MACHINE_SETUP_CAPTURE_LOG"
    # The names declared elsewhere, for the commit's own check.
    [ ! -f "$wm_declared" ] ||
      WM_T="$wm_target" awk '{ print "=" $0 "\t" ENVIRON["WM_T"] }' "$wm_declared" >> "$MACHINE_SETUP_CAPTURE_LOG"
  fi
  mv "$wm_new" "$wm_target"
}

# Writes the machine's current state back into the profile manifests. This is
# the reverse direction: the machine is the source of truth, the repo catches up.
cmd_capture() {
  load_profile
  echo "profile : $PROFILE"
  echo "writing : $PROFILE_DIR/$PROFILE.*"
  [ "$APPLY" -eq 1 ] || echo "mode    : DRY RUN — nothing will be written; re-run with --apply"
  echo
  check_repo_current

  tmp=$(mktemp -d)
  trap_tmp

  # A profile file holds only what common does not already provide, so capture
  # subtracts the common manifest instead of dumping the whole machine.
  # Not piped: a pipeline's status is sort's, and a list brew could not give
  # would read as nothing installed (sd:3536). No brew lists nothing.
  # --installed-on-request: a build-only dependency is a leaf too, and no
  # profile should name it (sd:5049).
  : > "$tmp/raw.tap"; : > "$tmp/raw.brew"; : > "$tmp/raw.cask"
  if command -v brew >/dev/null 2>&1 \
      && { ! bound_step 300 brew tap > "$tmp/raw.tap" 2>/dev/null \
        || ! bound_step 300 brew leaves --installed-on-request > "$tmp/raw.brew" 2>/dev/null \
        || ! bound_step 300 brew list --cask > "$tmp/raw.cask" 2>/dev/null; }; then
    echo "capture: brew could not list what is installed; nothing captured" >&2
    exit 1
  fi
  sort "$tmp/raw.tap" > "$tmp/have.tap"
  sort -u "$tmp/raw.brew" > "$tmp/have.brew"
  common_manifest tap  > "$tmp/common.tap"
  common_manifest brew | sed 's|.*/||' | sort -u > "$tmp/common.brew"
  comm -23 "$tmp/have.tap"  "$tmp/common.tap"  > "$tmp/out.tap"
  # Compare bare names, but write the spelling brew printed: `leaves`
  # tap-qualifies a third-party formula, and a bare name in the profile could
  # install a core formula of the same name instead. FILENAME, not NR == FNR:
  # an empty common manifest would make every machine line look like common.
  awk 'FILENAME == ARGV[1] { common[$0] = 1; next }
       { n = $0; sub(/.*\//, "", n); if (!(n in common)) print }' \
    "$tmp/common.brew" "$tmp/have.brew" > "$tmp/out.brew"
  sort "$tmp/raw.cask" > "$tmp/have.cask"
  common_manifest cask > "$tmp/common.cask"
  comm -23 "$tmp/have.cask" "$tmp/common.cask" > "$tmp/out.cask"
  # Only agents local-cron-jobs installed: another installer's agent under the
  # same prefix has no job file, so a profile naming it could never install it.
  for p in "$HOME/Library/LaunchAgents/$LABEL_PREFIX.cron."*.plist; do
    [ -e "$p" ] || continue
    n=$(basename "$p" .plist)
    n=${n#"$LABEL_PREFIX.cron."}
    cron_plist_ours "$p" "$n" 2>/dev/null || continue
    printf '%s\n' "$n"
  done | sort > "$tmp/have.cron"
  # This host's own jobs stay out of the profile too: the cron stage installs
  # them from their folder, and another machine sharing the profile has no
  # such job file to install.
  if ! host_cron_jobs > "$tmp/host.cron"; then
    echo "capture: cannot list the host cron jobs in cron-jobs/jobs/<host>/; nothing captured" >&2
    exit 1
  fi
  # Not piped: a pipeline's status is sort's, which would read a failure as none.
  if ! defined_cron_jobs > "$tmp/defined.raw"; then
    echo "capture: cannot list the cron-jobs job files; nothing captured" >&2
    exit 1
  fi
  sort "$tmp/defined.raw" > "$tmp/defined.cron"
  comm -23 "$tmp/have.cron" "$tmp/defined.cron" | while read -r n; do
    echo "  SKIPPED $n — installed, but no job file defines it; not adopted (cron-jobs.sh uninstall $n removes it)"
  done
  comm -12 "$tmp/have.cron" "$tmp/defined.cron" > "$tmp/have.cron.defined"
  mv "$tmp/have.cron.defined" "$tmp/have.cron"
  # The repository's own common.cron too (sd:8607): the cron stage installs
  # what it names on every machine, so writing those names into this
  # machine's <profile>.cron would duplicate a fleet line in a per-machine
  # file, and capture rewrites that file wholesale.
  # The role jobs too, which the stage adds itself: a captured line would
  # outlive a later `!` line (sd:10427). Not one the profile names itself:
  # a standby's own build-dispatch line must outlive the role (review).
  hub_ask
  { common_manifest cron; repo_cron_jobs; cat "$tmp/host.cron"
    role_cron_jobs | drop_negated "$(profile_entries "$PROFILE" cron)" exact
  } | sort -u > "$tmp/common.cron"
  comm -23 "$tmp/have.cron" "$tmp/common.cron" > "$tmp/out.cron"
  # Where each of those is declared, but for the role's: a role job the
  # profile names is not in the list, so none leaves the roster by it.
  # hcj_host is the folder host_cron_jobs read above.
  { common_manifest cron | cron_declared_in "$PROFILE_DIR/common.cron"
    repo_cron_jobs | cron_declared_in "$DIR/examples/profiles/common.cron"
    cron_declared_in "${hcj_host:-}/" < "$tmp/host.cron"
  } > "$tmp/out.cron.declared"

  if command -v mas >/dev/null 2>&1; then
    # Drop the trailing "(version)" column: it changes on every app update and
    # would make capture produce noise diffs.
    # Plain `sort`, not `sort -n`, because the next line subtracts
    # `common_manifest`, which sorts lexicographically -- and `comm` gives
    # silently wrong answers when its two inputs disagree on ordering. The two
    # orders diverge exactly when IDs differ in length: lexicographically
    # "1289583905" precedes "302584613", numerically it follows. Every other
    # kind here already sorts this way; mas was the only exception.
    # Id 0 is a beta or TestFlight build: `mas install 0` installs nothing, so
    # it has no place in a profile. A profile entry with the same name stays,
    # though: update counts it as installed, and a rebuild needs its store id.
    if ! bound_step 300 mas list > "$tmp/raw.mas" 2>/dev/null; then
      echo "capture: mas list did not answer; nothing captured" >&2
      exit 1
    fi
    sed -e 's/ *([^)]*)$//' -e 's/  */ /g' -e 's/^ *//' "$tmp/raw.mas" > "$tmp/all.mas"
    { grep -v '^0 ' "$tmp/all.mas" || :; } > "$tmp/have.pre"
    if [ -f "$PROFILE_DIR/$PROFILE.mas" ]; then
      sed -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/  */ /g' \
        "$PROFILE_DIR/$PROFILE.mas" \
        | awk 'NR == FNR { if (sub(/^0 /, "")) beta[$0] = 1; next }
               NF { n = $0; sub(/^[0-9]+ /, "", n); if (n in beta) print }' \
          "$tmp/all.mas" - >> "$tmp/have.pre"
    fi
    sort -u "$tmp/have.pre" > "$tmp/have.mas"
    common_manifest mas > "$tmp/common.mas"
    comm -23 "$tmp/have.mas" "$tmp/common.mas" > "$tmp/out.mas"
  else
    : > "$tmp/out.mas"
  fi

  for kind in tap brew cask cron mas; do
    n=$(wc -l < "$tmp/out.$kind" | tr -d ' ')
    echo "  $kind: $n entries"
    if [ "$APPLY" -eq 1 ]; then
      write_manifest "$PROFILE_DIR/$PROFILE.$kind" "$tmp/out.$kind" \
        "# $PROFILE machine $kind. Captured by machine-setup.sh capture."
    fi
  done

  # Standalone app names, for cross-machine tracking. No per-app cask
  # search: that ran one brew search per app, nightly under --additive
  # (sd:3548). A subshell, as the scan sets its own $tmp.
  app_ok=1
  ( standalone_scan "$tmp/scan.app" ) 2>/dev/null || app_ok=0
  if [ "$app_ok" -eq 1 ]; then
    sort "$tmp/scan.app" > "$tmp/out.app"
    n=$(wc -l < "$tmp/out.app" | tr -d ' ')
    echo "  app: $n entries"
  else
    echo "  app: UNKNOWN — the standalone app scan failed; $PROFILE.app not written"
  fi
  if [ "$APPLY" -eq 1 ] && [ "$app_ok" -eq 1 ]; then
    write_manifest "$PROFILE_DIR/$PROFILE.app" "$tmp/out.app" \
      "# $PROFILE machine standalone apps (no App Store receipt, not brew-managed)." \
      "# Informational: nothing installs these."
  fi

  echo
  capture_agents "$tmp"

  # Additive mode captures rosters only. The remaining stages copy file
  # *content* -- dotfiles, macOS defaults, iTerm2 preferences, agent plists --
  # where "additive" has no meaning: a changed line is neither an addition nor
  # a removal, and there is no safe direction to automate. Those stay a
  # deliberate `capture --apply`, read by a person.
  if [ "$ADDITIVE" -eq 0 ]; then
    echo
    capture_macos
    echo
    capture_spotlight "$tmp"
    echo
    capture_iterm2 "$tmp"
    echo
    capture_dotfiles "$tmp"
  fi
  echo
  echo "  services are not auto-captured: which local-* services a machine should"
  echo "  run is a decision, not an observation. Edit $PROFILE.service by hand."
  [ "$APPLY" -eq 1 ] && echo && review_hint
  if [ "$ADDITIVE_HELD" -gt 0 ]; then
    echo
    echo "held    : $ADDITIVE_HELD manifest(s) not written — entries would have been"
    echo "          removed. A removal is a person's call, so this exits non-zero:"
    echo "          it is rare, which is what makes it worth a notification."
    return 3
  fi
  return 0
}

# Where to read what capture just wrote.
review_hint() {
  rh_repo=$(profile_repo)
  if [ -n "$rh_repo" ]; then
    echo "  review with: git -C $rh_repo diff"
  else
    echo "  review what changed under $CONFIG_DIR (not under version control)"
  fi
}

# `<name><tab><file>` for each cron job on stdin: the file, or with a
# trailing slash the job's own file in that folder.
cron_declared_in() { # file or folder/
  CDI="$1" awk '{ f = ENVIRON["CDI"]; print $0 "\t" (f ~ /\/$/ ? f $0 ".job" : f) }'
}

# Common's entries this profile keeps: capture subtracts these, so an entry a
# `!` line drops is the machine's to record again (sd:4853).
common_manifest() {
  cm_neg=$(profile_drops "$PROFILE" "$1")
  profile_entries common "$1" | sort | drop_negated "$cm_neg"
}

# Lines in file $1 with a URL that carries a password, as in
# https://user:pass@host: basic auth in a command or a git remote. A user
# alone (ssh://git@host) is no secret, and a password that starts with `$`
# is an indirection, as the dotfile scans below read one (sd:11269).
url_password_lines() {
  grep -cIE '[A-Za-z][A-Za-z0-9+.-]*://[^/@[:space:]:"'"'"'<>]+:[^/@[:space:]$"'"'"'<>][^/@[:space:]"'"'"'<>]*@' "$1" 2>/dev/null || true
}

# A dotfile is only copied in after it passes a credential scan, so a key
# pasted into .zshrc cannot reach the repo by way of capture. Only the
# DOTFILES allowlist is captured: a command under .local/bin/ installs from
# the config folder one way and is edited there, so a credential written
# into the live copy never reaches the checkout (sd:11269).
capture_dotfiles() {
  tmp="$1"
  echo "  dotfiles:"
  for f in $DOTFILES; do
    src="$HOME/$f"
    if [ ! -f "$src" ]; then
      echo "    --      $f absent on this machine"
      continue
    fi
    # A value of ${OTHER_VAR} is an indirection, not a credential — the tool
    # config files deliberately reference ~/.bash_profile instead of holding a
    # second copy, and refusing them would mean they could never be captured.
    hits=$(grep -cIE '(API_KEY|_TOKEN|SECRET|PASSWORD|AKIA|ghp_|github_pat_|sk-[A-Za-z0-9]{16,})[A-Za-z_]*[[:space:]]*=[[:space:]]*["'"'"']?[^$"'"'"'[:space:]]' "$src" 2>/dev/null || true)
    hits=${hits:-0}
    # Keyword scan misses a bare high-entropy value under an innocuous key
    # (that is how a 32-hex token once reached the repo via .gitconfig), so
    # also refuse long hex/base64-shaped assignment values.
    ent=$(grep -cIE '=[[:space:]]*["'"'"']?([0-9a-fA-F]{32,}|[A-Za-z0-9+/]{40,}={0,2})["'"'"']?[[:space:]]*$' "$src" 2>/dev/null || true)
    ent=${ent:-0}
    # Both patterns above are shell-assignment shaped. A JSON or YAML dotfile
    # writes "github_personal_access_token": "ghp_..." with a colon, which
    # slipped past both — so also match colon-shaped secret keys and any
    # recognizable provider token prefix anywhere on the line.
    js=$(grep -cIE '"?[A-Za-z_]*(api_?key|token|secret|password|credential)[A-Za-z_]*"?[[:space:]]*:' "$src" 2>/dev/null || true)
    js=${js:-0}
    pfx=$(grep -cIE '(gh[pousr]_|github_pat_|xox[baprs]-|sk-[A-Za-z0-9]|AKIA|AIza|glpat-)[A-Za-z0-9_-]{16,}' "$src" 2>/dev/null || true)
    pfx=${pfx:-0}
    url=$(url_password_lines "$src")
    hits=$((hits + ent + js + pfx + ${url:-0}))
    if [ "$hits" -gt 0 ]; then
      echo "    REFUSED $f — $hits credential-shaped assignment(s); not captured"
      continue
    fi
    # Captured without the lines a login writes; see dotfile_session_re.
    src=$(dotfile_view "$f" "$src" "$tmp/dotfile-view")
    prof="$DOTFILE_DIR/$PROFILE/$f"
    common="$DOTFILE_DIR/common/$f"
    shared="$common"
    if ! src=$(dotfile_guarded "$f" "$src" "$tmp/dotfile-guarded") ||
        { [ -f "$common" ] && ! shared=$(dotfile_guarded "$f" "$common" "$tmp/dotfile-shared"); }; then
      die "capture: cannot read $f in its guarded form; not written"
    fi
    if [ -f "$common" ] && cmp -s "$src" "$shared"; then
      # common/ already carries this exact file. Writing a profile copy too
      # would be a duplicate that goes stale the next time common changes.
      if [ -f "$prof" ]; then
        if [ "$APPLY" -eq 1 ]; then
          capture_backup "$prof"
          rm -f "$prof"
        fi
        echo "    drop    $f — now identical to common/, profile copy removed"
      else
        echo "    ok      $f unchanged (common)"
      fi
    elif [ -f "$prof" ] && cmp -s "$src" "$prof"; then
      echo "    ok      $f unchanged"
    else
      if [ "$APPLY" -eq 1 ]; then
        mkdir -p "$(dirname "$prof")"
        capture_backup "$prof"
        cp "$src" "$prof"
      fi
      echo "    capture $f"
    fi
  done
  for f in $(dotfile_list); do
    case "$f" in
      .local/bin/*) echo "    skip    $f (a command: edit its copy in the config folder)" ;;
    esac
  done
  for f in $DOTFILES_DENY; do
    echo "    skip    $f (holds live credentials — never tracked)"
  done
}

# The LaunchAgent plists this repo owns, in one place because capture_agents
# and candidates_agent must agree on the answer: <prefix>.*, plus the label
# globs MACHINE_SETUP_AGENT_GLOBS names (space-separated, e.g. `org.example.*`)
# for agents some other installer writes under its own prefix. A label that
# once carried the account name needed a glob wider than one prefix, and the
# narrower one reported 0 on a machine with two such agents running.
# A label the profile's .agent already names is owned too, while its plist
# is installed: a capture run without the glob wrote the work roster empty
# (sd:3106).
# <prefix>.cron.* is excluded throughout: local-cron-jobs owns those and they
# are reported under `cron`.
owned_agent_plists() {
  # shellcheck disable=SC2086 # the globs expand here, on purpose
  for oap in "$HOME/Library/LaunchAgents/$LABEL_PREFIX".*.plist \
             $(for oag in ${MACHINE_SETUP_AGENT_GLOBS:-}; do printf '%s ' "$HOME/Library/LaunchAgents/$oag.plist"; done) \
             $(manifest agent | while read -r oal; do printf '%s ' "$HOME/Library/LaunchAgents/$oal.plist"; done); do
    [ -e "$oap" ] || continue
    case "$(basename "$oap" .plist)" in "$LABEL_PREFIX.cron."*) continue ;; esac
    cron_jobs_plist "$oap" 2>/dev/null && continue
    echo "$oap"
  done | sort -u
}

# Does this plist run a local-cron-jobs job, whatever its label? A glob wider
# than the prefix can reach one, and it belongs under `cron`, not the agent
# roster (sd:3106). The ProgramArguments shape is cron_plist_ours' mark.
cron_jobs_plist() { # plist path
  python3 - "$1" <<'PY'
import plistlib, sys
try:
    with open(sys.argv[1], "rb") as f:
        args = plistlib.load(f).get("ProgramArguments")
except Exception:
    sys.exit(1)
# Since sd:6466 the job starts under job-launch, as cron_plist_ours reads it.
if (isinstance(args, list) and len(args) == 5 and isinstance(args[0], str)
        and args[0].endswith("/job-launch")):
    args = args[1:]
sys.exit(0 if isinstance(args, list) and len(args) == 4 and args[0] == "/bin/bash"
         and isinstance(args[1], str) and args[1].endswith("/local-cron-jobs/cron-jobs.sh")
         and args[2] == "exec" else 1)
PY
}

# Personal daemons captured into launchagents/. Same credential scan idea as
# dotfiles: a plist can carry secrets in EnvironmentVariables, so a
# credential-shaped value refuses the capture and keeps the label out of the
# manifest.
capture_agents() {
  tmp="$1"
  echo "  agents:"
  : > "$tmp/have.agent"
  # `launchctl disable` turns an agent off and leaves its plist installed; the
  # roster must not turn it back on (sd:3183). A failed read says nothing about
  # any label, so those agents are captured as before, with a line saying so.
  if ! disabled=$(launchctl print-disabled "gui/$(id -u)" 2>/dev/null); then
    disabled=
    echo "    UNKNOWN launchctl could not list the disabled agents; disabled ones are captured as installed"
  fi
  for pl in $(owned_agent_plists); do
    label=$(basename "$pl" .plist)
    if printf '%s\n' "$disabled" | grep -qF -e "\"$label\" => disabled" -e "\"$label\" => true"; then
      echo "    SKIPPED $label — launchctl reports it disabled; not captured"
      continue
    fi
    hits=$(grep -cIE '(API_KEY|_TOKEN|SECRET|PASSWORD|AKIA|ghp_|github_pat_|sk-[A-Za-z0-9]{16,})' "$pl" 2>/dev/null || true)
    ent=$(grep -cIE '>([0-9a-fA-F]{32,}|[A-Za-z0-9+/]{40,}={0,2})<' "$pl" 2>/dev/null || true)
    url=$(url_password_lines "$pl")
    hits=$(( ${hits:-0} + ${ent:-0} + ${url:-0} ))
    if [ "$hits" -gt 0 ]; then
      echo "    REFUSED $label — $hits credential-shaped value(s); not captured"
      continue
    fi
    echo "$label" >> "$tmp/have.agent"
    # Against the tracked plist as the agents stage installs it, so a
    # placeholder file that renders to this plist is not a change.
    if [ -f "$AGENT_DIR/$label.plist" ]; then
      agent_render "$label" "$AGENT_DIR/$label.plist" "$tmp/rendered.plist"
    else
      rm -f "$tmp/rendered.plist"
    fi
    if [ -f "$tmp/rendered.plist" ] && cmp -s "$pl" "$tmp/rendered.plist"; then
      echo "    ok      $label unchanged"
    else
      # Additive mode records the label in the roster but does not copy the
      # plist: the file is content, and a changed plist is neither an addition
      # nor a removal. Copying it unattended is how a hand-edited agent, or one
      # rewritten by an installer, becomes the declared version with nobody
      # reading the diff.
      if [ "$APPLY" -eq 1 ] && [ "$ADDITIVE" -eq 0 ]; then
        mkdir -p "$AGENT_DIR"
        capture_backup "$AGENT_DIR/$label.plist"
        cp "$pl" "$AGENT_DIR/$label.plist"
        echo "    capture $label"
      elif [ "$ADDITIVE" -eq 1 ]; then
        echo "    roster  $label (plist not copied: --additive)"
      else
        echo "    capture $label"
      fi
    fi
  done
  sort -o "$tmp/have.agent" "$tmp/have.agent"
  common_manifest agent > "$tmp/common.agent"
  comm -23 "$tmp/have.agent" "$tmp/common.agent" > "$tmp/out.agent"
  n=$(wc -l < "$tmp/out.agent" | tr -d ' ')
  echo "    manifest: $n label(s)"
  if [ "$APPLY" -eq 1 ]; then
    write_manifest "$PROFILE_DIR/$PROFILE.agent" "$tmp/out.agent" \
      "# $PROFILE machine launch agents. Captured by machine-setup.sh capture." \
      "# Plists live in launchagents/; $LABEL_PREFIX.cron.* belongs to local-cron-jobs."
  fi
}

# Rewrites the values in <profile>.macos from the machine. The key LIST is
# curated by hand (see stage_macos comment); capture only refreshes values.
capture_macos() {
  f="$PROFILE_DIR/$PROFILE.macos"
  echo "  macos:"
  if [ ! -f "$f" ]; then
    echo "    --      no $PROFILE.macos manifest; add keys by hand"
    return 0
  fi
  out=""
  n=0
  while IFS= read -r raw; do
    line=$(echo "$raw" | sed -e 's/#.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
    if [ -z "$line" ]; then out="$out$raw
"; continue; fi
    dom=$(echo "$line" | awk '{print $1}')
    key=$(echo "$line" | awk '{print $2}')
    typ=$(echo "$line" | awk '{print $3}')
    # `|| :`: an unset key exits 1, and a bare assignment under set -e
    # would end the whole capture there (sd:1432).
    cur=$(defaults read "$dom" "$key" 2>/dev/null || :)
    if [ -z "$cur" ]; then
      out="$out$raw
"
      echo "    keep    $dom $key (unset on this machine)"
    else
      if [ "$typ" = "bool" ]; then
        case "$cur" in 1) cur=true ;; 0) cur=false ;; esac
      fi
      out="$out$dom $key $typ $cur
"
      n=$((n + 1))
    fi
  done < "$f"
  echo "    refreshed $n value(s)"
  if [ "$APPLY" -eq 1 ] && ! printf '%s' "$out" | cmp -s - "$f"; then
    capture_backup "$f"
    printf '%s' "$out" > "$f"
  fi
}

# Absolute paths on stdin, with $HOME written as `~`: the form
# <profile>.spotlight is kept in.
spotlight_abbrev() {
  awk -v h="$HOME" '
    $0 == h { print "~"; next }
    index($0, h "/") == 1 { print "~" substr($0, length(h) + 1); next }
    { print }
  '
}

# Writes the live Spotlight privacy list into <profile>.spotlight, the way
# capture_macos refreshes <profile>.macos. Paths under $HOME are written back
# as `~/...` so the file reads the same on an account with another name, and
# entries common.spotlight already holds are left out. Reading needs sudo and
# Full Disk Access; without them this says why and writes nothing.
capture_spotlight() { # tmpdir
  cs_tmp="$1"
  cs_f="$PROFILE_DIR/$PROFILE.spotlight"
  echo "  spotlight:"
  if ! spotlight_read "$cs_tmp/have.spotlight"; then
    echo "    --      not read: $SPOTLIGHT_WHY; $SPOTLIGHT_FIX"
    return 0
  fi
  spotlight_abbrev < "$cs_tmp/have.spotlight" | sort -u > "$cs_tmp/live.spotlight"
  # Both sides in one form, or `~/repos/` in common misses the live path.
  common_manifest spotlight | spotlight_expand | spotlight_abbrev | sort -u \
    > "$cs_tmp/common.spotlight"
  comm -23 "$cs_tmp/live.spotlight" "$cs_tmp/common.spotlight" > "$cs_tmp/out.spotlight"
  n=$(grep -c . "$cs_tmp/out.spotlight" || :)
  echo "    $n exclusion(s)"
  # No list and no file: a header-only manifest would say nothing.
  if [ "$n" -eq 0 ] && [ ! -f "$cs_f" ]; then
    return 0
  fi
  if [ "$APPLY" -eq 1 ]; then
    write_manifest "$cs_f" "$cs_tmp/out.spotlight" \
      "# $PROFILE machine Spotlight privacy exclusions. Captured by machine-setup.sh capture." \
      "# One absolute path per line; a leading ~ is this account's home. The system" \
      "# stage adds a missing path and restarts mds. It never removes one."
  fi
}

# The prefs folder is an observation, not a decision: the Drive mount path
# differs per machine, so capture refreshes it like any other local value.
capture_iterm2() { # tmpdir
  it_tmp="$1"
  echo "  iterm2:"
  dir=$(defaults read com.googlecode.iterm2 PrefsCustomFolder 2>/dev/null || :)
  on=$(defaults read com.googlecode.iterm2 LoadPrefsFromCustomFolder 2>/dev/null || :)
  if [ -z "$dir" ] || [ "$on" != "1" ]; then
    echo "    --      iTerm2 is not loading prefs from a custom folder; nothing to capture"
    return 0
  fi
  if [ "$dir" = "$(manifest iterm2 | head -1)" ]; then
    echo "    ok      prefs folder unchanged"
    return 0
  fi
  echo "    capture prefs folder $dir"
  if [ "$APPLY" -eq 1 ]; then
    printf '%s\n' "$dir" > "$it_tmp/out.iterm2"
    write_manifest "$PROFILE_DIR/$PROFILE.iterm2" "$it_tmp/out.iterm2" \
      "# $PROFILE machine iTerm2 prefs folder. Captured by machine-setup.sh capture." \
      "# One path: the folder iTerm2 loads and saves com.googlecode.iterm2.plist from."
  fi
}

# ------------------------------------------------------------ candidates ----

# What a machine COULD be told to run, as opposed to what it already has.
# Service, cron and agent have no package manager to ask, so they are
# discovered from the filesystem, from local-cron-jobs and from launchd.
# Read-only in every kind — filing is a decision.
