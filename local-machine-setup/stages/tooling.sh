# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the tooling stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# A .node line may carry `link` (sd:4853): RELEASE_BIN's node, npm and npx
# then point at fnm's newest installed node of that major, where launchd and
# cron jobs find it (cron-jobs.sh puts ~/.local/bin on JOB_PATH). One line
# may; with two, no link changes. A file there that is not a link stays.
node_link() {
  nl_major=$(manifest node | awk '$2 == "link" { print $1 }')
  [ -n "$nl_major" ] || return 0
  nl_n=$(printf '%s\n' "$nl_major" | grep -c '^')
  if [ "$nl_n" -gt 1 ]; then
    note_failure "node: $nl_n .node lines carry link; one may, so no link changed" 1
    return 0
  fi
  case "$nl_major" in *[!0-9]*)
    note_failure "node: '$nl_major link' names no major; no link changed" 1
    return 0 ;;
  esac
  nl_v=$(fnm ls 2>/dev/null | awk -v m="$nl_major" '
    { for (i = 1; i <= NF; i++) if ($i ~ ("^v" m "\\.[0-9]+\\.[0-9]+$")) {
        split(substr($i, 2), p, ".")
        if (best == "" || p[2] + 0 > b2 || (p[2] + 0 == b2 && p[3] + 0 > b3)) { best = $i; b2 = p[2] + 0; b3 = p[3] + 0 }
      } }
    END { if (best != "") print best }' || :)
  if [ -z "$nl_v" ]; then
    echo "  MISSING node link $nl_major: fnm has no v$nl_major"
    return 0
  fi
  nl_node=$(fnm exec --using="$nl_v" -- sh -c 'command -v node' 2>/dev/null </dev/null || :)
  nl_dir=${nl_node%/node}
  if [ "$nl_dir" = "$nl_node" ] || [ ! -x "$nl_node" ]; then
    note_failure "node link $nl_major: fnm names no node for $nl_v; no link changed" 1
    return 0
  fi
  nl_ok=1
  for nl_b in node npm npx; do
    nl_dst="$RELEASE_BIN/$nl_b"
    if [ ! -e "$nl_dir/$nl_b" ]; then
      nl_ok=0
      note_failure "node link $nl_major: no $nl_b in $nl_dir; $nl_dst not changed" 1
    elif [ -L "$nl_dst" ] && [ "$(readlink "$nl_dst")" = "$nl_dir/$nl_b" ]; then
      :
    elif [ -d "$nl_dst" ] || { [ -e "$nl_dst" ] && [ ! -L "$nl_dst" ]; }; then
      nl_ok=0
      echo "  DIFFERS node link $nl_major: $nl_dst is not a symlink; left alone"
    else
      nl_ok=0
      if [ -L "$nl_dst" ]; then
        echo "  DIFFERS node link $nl_major: $nl_dst -> $(readlink "$nl_dst"), not $nl_v"
      else
        echo "  MISSING node link $nl_major: $nl_dst -> $nl_dir/$nl_b"
      fi
      run node_link_one "$nl_dir/$nl_b" "$nl_dst"
    fi
  done
  [ "$nl_ok" -eq 0 ] || echo "  ok      node link $nl_major -> $nl_v"
}

# ln -s beside the link, then mv over it: the link is never absent. A
# temporary link an interrupted run left goes first.
node_link_one() { # target, link
  rm -f "$2.link."*
  { mkdir -p "${2%/*}" && ln -s "$1" "$2.link.$$" && mv -f "$2.link.$$" "$2"; } || { rm -f "$2.link.$$"; return 1; }
}

# Developer tooling that doctor already checks for: fnm node versions,
# rtk hooks, and the mailto handler (via duti, in common.brew). Also the
# global npm CLIs of the .npm files, which status reports through this stage.
# Everything is idempotent — present things are skipped, not reinstalled.
# The hub's OTLP endpoint and protocol, the one value both agents' exports
# take (sd:6944): `telemetry.sh endpoint` answers it, on the hub its
# loopback one, on a satellite (hub.json) the hub's tailnet route
# (sd:6945). Sets TELEMETRY_ENDPOINT, TELEMETRY_PROTOCOL and
# TELEMETRY_OTEL (the claude_settings.py arguments); all three are empty
# on a machine that is neither. GENAI_TRACES_MODE=off (sd:12651) sets
# TELEMETRY_OFF=1 and TELEMETRY_OTEL=--otel-off: the stage then takes the
# export it added out of both agents, as `endpoint` prints nothing. A hub that is down drops the export; the
# OTel exporters send in the background, so no session waits on it.
telemetry_endpoint() {
  TELEMETRY_ENDPOINT="" TELEMETRY_PROTOCOL="" TELEMETRY_OTEL="" TELEMETRY_OFF=""
  if plain_hub || hub_holder; then
    te_kind=
  elif [ -e "$SD_HUB_CONFIG" ]; then
    te_kind=tailnet
  else
    return 0
  fi
  if [ "$(sh "$ROOT/local-telemetry/telemetry.sh" mode 2>/dev/null </dev/null)" = off ]; then
    TELEMETRY_OFF=1 TELEMETRY_OTEL=--otel-off
    return 0
  fi
  # Claude exports metrics and logs, codex logs: a collector with a traces
  # pipeline alone drops both (sd:6942 adds the other two).
  if ! awk '/^  pipelines:/ { p = 1; next } p && /^    metrics:/ { m = 1 } p && /^    logs:/ { l = 1 }
            END { exit !(m && l) }' "$ROOT/local-telemetry/collector.yaml" 2>/dev/null; then
    echo "  SKIP    agent telemetry: local-telemetry has no metrics and logs pipelines (sd:6942)"
    return 0
  fi
  # shellcheck disable=SC2086 # te_kind is empty or one word
  te_out=$(sh "$ROOT/local-telemetry/telemetry.sh" endpoint $te_kind 2>/dev/null </dev/null) || {
    echo "  SKIP    agent telemetry: telemetry.sh endpoint${te_kind:+ $te_kind} did not answer"
    return 0
  }
  TELEMETRY_ENDPOINT=$(printf '%s\n' "$te_out" | sed -n 's/^OTEL_EXPORTER_OTLP_ENDPOINT=//p')
  TELEMETRY_PROTOCOL=$(printf '%s\n' "$te_out" | sed -n 's/^OTEL_EXPORTER_OTLP_PROTOCOL=//p')
  [ -n "$TELEMETRY_ENDPOINT" ] && [ -n "$TELEMETRY_PROTOCOL" ] || {
    TELEMETRY_ENDPOINT="" TELEMETRY_PROTOCOL=""
    return 0
  }
  TELEMETRY_OTEL="--otel $TELEMETRY_ENDPOINT $TELEMETRY_PROTOCOL $(hostname -s | tr '[:upper:]' '[:lower:]')"
}

# The pack settings common.sdconfig and <profile>.sdconfig name, one
# `key value` line each (sd:9142): `sd config set` writes one this machine's
# pack config lacks or holds differently. The profile's line for a key wins
# over common's (manifest's `sort -u` would keep both); a profile's `!key`
# line drops common's and leaves this machine's value alone. An
# `unset key` line unsets the key here (sd:9218): only this machine's own
# `sd.*` keys, which the pack's sd_lib names, since a fleet or plugin key is
# one workflow database row for every machine. A key a file both sets and
# unsets, or whose unset line is malformed, FAILS and writes nothing.
# Only a read that answers "not set" counts as unset: any other failed read,
# or a line with no value, is a FAILED line and writes nothing.
sd_settings() {
  # Each key's winning line, profile over common; a key with a conflict or a
  # bad unset line anywhere becomes `<file> FAIL <reason>` instead.
  # A `!key` drops common's line for the key itself, set or unset alike:
  # drop_negated reads a line's first word, `unset` for an unset line.
  ss_lines=$( { profile_entries common sdconfig | sed 's/^/common /'
      profile_entries "$PROFILE" sdconfig | sed "s/^/$PROFILE /"
    } | SS_NEG="$(profile_drops "$PROFILE" sdconfig)" awk '
      BEGIN { m = split(ENVIRON["SS_NEG"], a, "\n"); for (i = 1; i <= m; i++) { sub(/^[[:space:]]+/, "", a[i]); sub(/[[:space:]].*/, "", a[i]); if (a[i] != "") neg[a[i]] = 1 } }
      { if ($2 == "unset") { k = (NF < 3) ? "unset" : $3; kind = "u" } else { k = $2; kind = "s" }
        if ($1 == "common" && (k in neg)) next
        if (kind == "u" && NF < 3 && !(k in bad)) { bad[k] = "unset needs a key"; badsrc[k] = $1 }
        else if (kind == "u" && NF > 3 && !(k in bad)) { bad[k] = "unset " k " takes no value"; badsrc[k] = $1 }
        id = $1 SUBSEP k
        if ((id in kinds) && kinds[id] != kind && !(k in bad)) { bad[k] = k " is both set and unset"; badsrc[k] = $1 }
        kinds[id] = kind
        if (!(k in at)) order[++n] = k; at[k] = $0 }
      END { for (i = 1; i <= n; i++) { k = order[i]; print (k in bad) ? badsrc[k] " FAIL " bad[k] : at[k] } }')
  [ -n "$ss_lines" ] || return 0
  ss_sd="$SD_PACK_ROOT/bin/sd"
  if [ ! -x "$ss_sd" ]; then
    echo "  SKIP    sd settings: no $ss_sd (the repos stage clones the pack)"
    return 0
  fi
  ss_err=$(mktemp)
  # The key list gates unset lines only; a failed load leaves set lines working.
  # Each per-machine key, then `held` when config.json holds it, an empty
  # value too, which `config get` reads as not set (sd:9226); else `-`.
  ss_mine=
  if printf '%s\n' "$ss_lines" | awk '$2 == "unset" { f = 1 } END { exit !f }'; then
    ss_krc=0
    # sd_lib sits in lib/sd_pack since pack sd:11310, in bin/ before it.
    ss_mine=$(bound_step 30 python3 -I -c 'import sys
sys.path[:0] = [sys.argv[1] + "/lib/sd_pack", sys.argv[1] + "/bin"]
import sd_lib
try:
    held = sd_lib.machine_config().get("config")
except Exception as error:
    print(error, file=sys.stderr)
    sys.exit(3)
held = held.get("sd") if isinstance(held, dict) else None
held = held if isinstance(held, dict) else {}
for k in sorted(set(sd_lib.CORE_CONFIG) - set(sd_lib.FLEET_KEYS)):
    print("sd." + k, "held" if k in held else "-")' "$SD_PACK_ROOT" 2>"$ss_err" </dev/null) || ss_krc=$?
    if [ "$ss_krc" -ne 0 ]; then
      # A timeout's own message is the command, inline script and all.
      # Exit 3 is the probe's own: config.json, not the key list, failed.
      ss_why="the pack's key list did not load: timed out"
      [ "$ss_krc" -eq 124 ] || ss_why=$(grep -v '^\[step ' "$ss_err" | tail -1)
      case $ss_krc in
        124) ;;
        3) ss_why="the machine config did not load: $ss_why" ;;
        *) ss_why="the pack's key list did not load: $ss_why" ;;
      esac
      note_failure "sd settings: $ss_why" 1
      ss_mine=
    fi
  fi
  printf '%s\n' "$ss_lines" | while read -r ss_from ss_key ss_want; do
    if [ "$ss_key" = FAIL ]; then
      note_failure "$ss_from.sdconfig: $ss_want" 1
      continue
    fi
    ss_unset=
    if [ "$ss_key" = unset ]; then
      ss_unset=1 ss_key=$ss_want ss_want=
    elif [ -z "$ss_want" ]; then
      note_failure "$ss_from.sdconfig: $ss_key has no value" 1
      continue
    fi
    # Keys another writer owns; a profile line would undo it on every run.
    # bulkmove sets the root to where it moved the data (and deleted the
    # old copy); cswap publishes its account each tick; the operator sets
    # the hub name after a failover.
    ss_owner=
    case "$ss_key" in
      sd.bulk_storage_root) ss_owner="the bulkmove stage's" ;;
      sys.cswap_account) ss_owner="local-cswap's" ;;
      sd.hub_name) ss_owner="the hub role's" ;;
      sd.tmp_disk) ss_owner="the tmpdisk stage's" ;;
    esac
    if [ -n "$ss_owner" ]; then
      note_failure "$ss_from.sdconfig: $ss_key is $ss_owner to set" 1
      continue
    fi
    if [ -n "$ss_unset" ] && [ -z "$ss_mine" ]; then
      continue  # the key list did not load: FAILED above, and nothing is unset
    fi
    if [ -n "$ss_unset" ] && ! printf '%s\n' "$ss_mine" | awk -v k="$ss_key" '$1 == k { f = 1 } END { exit !f }'; then
      note_failure "$ss_from.sdconfig: $ss_key is no per-machine sd setting (a fleet or plugin key is one row for every machine)" 1
      continue
    fi
    # stderr apart: a warning on a good read is no part of the value.
    ss_rc=0
    ss_have=$(bound_step 30 "$ss_sd" config get "$ss_key" 2>"$ss_err" </dev/null) || ss_rc=$?
    if [ "$ss_rc" -ne 0 ]; then
      if grep -qF "$ss_key is not set" "$ss_err"; then
        ss_have=
      else
        note_failure "sd config get $ss_key: $(head -1 "$ss_err")" "$ss_rc"
        continue
      fi
    fi
    if [ -n "$ss_unset" ]; then
      if [ -n "$ss_have" ]; then
        echo "  DIFFERS sd setting $ss_key is $ss_have, want unset"
        run bound_step 30 "$ss_sd" config unset "$ss_key"
      elif printf '%s\n' "$ss_mine" | awk -v k="$ss_key" '$1 == k && $2 == "held" { f = 1 } END { exit !f }'; then
        echo "  DIFFERS sd setting $ss_key holds an empty value, want unset"
        run bound_step 30 "$ss_sd" config unset "$ss_key"
      else
        echo "  ok      sd setting $ss_key unset"
      fi
    elif [ "$ss_have" = "$ss_want" ]; then
      echo "  ok      sd setting $ss_key=$ss_want"
    else
      echo "  DIFFERS sd setting $ss_key is ${ss_have:-unset}, want $ss_want"
      run bound_step 30 "$ss_sd" config set "$ss_key" "$ss_want"
    fi
  done
  rm -f "$ss_err"
}

# The env.sh block that gives headless claude the setup token of the account
# cswap made active (sd:9905): one Keychain item per account
# (service claude-code-oauth-token-<email>, account <organizationUuid>: an
# account is its email and its organization), the plain item its fallback. Quoted
# heredoc: the block expands when env.sh is sourced, never here. No line may
# fail: a `set -e` shell that sources env.sh (cron jobs) would stop there.
# The block turns xtrace off around the key and back on after: the Bash
# profile and zsh source env.sh directly, past st_shell_env.
claude_token_block_text() {
  cat <<'TOKENEOF'
# >>> machine-setup: claude token per cswap account (sd:9905)
# One `claude setup-token` key per account in the Keychain, stored by
# `cswap.sh keys` under its email and organization; headless runs follow
# the account in ~/.claude.json. No xtrace while the key is read.
# Its own flag: the secrets load block around it keeps __st_x (sd:13063).
_cc_x=; case $- in *x*) _cc_x=1; set +x;; esac
# One read of ~/.claude.json: cswap may swap it between two reads.
_cc_json="$(cat "$HOME/.claude.json" 2>/dev/null)" || _cc_json=
_cc_acct="$(printf '%s' "$_cc_json" | /usr/bin/plutil -extract oauthAccount.emailAddress raw -o - - 2>/dev/null)" || _cc_acct=
_cc_org="$(printf '%s' "$_cc_json" | /usr/bin/plutil -extract oauthAccount.organizationUuid raw -o - - 2>/dev/null)" || _cc_org=
export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN="$( { [ -n "$_cc_acct" ] && [ -n "$_cc_org" ] && security find-generic-password -s "claude-code-oauth-token-$_cc_acct" -a "$_cc_org" -w 2>/dev/null; } || security find-generic-password -s claude-code-oauth-token -w 2>/dev/null)"
unset _cc_json _cc_acct _cc_org
[ -z "$_cc_x" ] || set -x; unset _cc_x
# <<< machine-setup: claude token per cswap account
TOKENEOF
}

# Replace the old export in env.sh with the block, and no other line. The
# write trusts no earlier read (sd:13077): it takes one snapshot, finds
# the export again in it by its text (the one line that sets the
# variable), writes a 600 temp file in the same folder, and renames only
# while env.sh still equals the snapshot, so a save in between wins and
# the next run migrates. A crash leaves the old file whole. Text reaches
# awk through the environment and the file on stdin, as below.
claude_token_block_write() { # env.sh
  ctw_tmp="$1.sd9905.$$"
  ctw_snap="$1.sd9905.$$.read"
  ctw_new=$(claude_token_block_text) || return 1
  if (umask 077
      cat "$1" > "$ctw_snap" || exit 1
      # awk drops a line's bytes from a NUL on: such a file is not
      # rewritten here.
      tr -d '\000' < "$ctw_snap" | cmp -s - "$ctw_snap" || exit 1
      # 1 when the last byte is a newline: the copy ends as the file does.
      ctw_nl=$(tail -c 1 "$ctw_snap" | wc -l | tr -d ' ')
      CTW_OLD=$CTB_OLD_ERE CTW_ANY=$CTB_ANY_ERE CTW_NEW=$ctw_new CTW_NL=$ctw_nl awk '
        $0 ~ ENVIRON["CTW_ANY"] { any++ }
        { line = $0 }
        $0 ~ ENVIRON["CTW_OLD"] { old++; line = ENVIRON["CTW_NEW"] }
        { printf "%s%s", (NR > 1 ? "\n" : ""), line }
        END {
          if (old != 1 || any != 1) exit 1
          if (ENVIRON["CTW_NL"] == 1) printf "\n"
        }' < "$ctw_snap" > "$ctw_tmp" || exit 1
      cmp -s "$ctw_snap" "$1") &&
      mv "$ctw_tmp" "$1"; then
    rm -f "$ctw_snap"
    return 0
  fi
  rm -f "$ctw_tmp" "$ctw_snap"
  return 1
}

# Rewrite the old block's two flag lines in env.sh to the block's own
# flag, and no other byte: the operator may have edited the rest of the
# block (sd:13063). The write trusts no earlier read: it takes one
# snapshot of the file, finds the lines again in it by their exact text
# (one start marker, open, close, end marker, in that order, each once),
# and renames only while env.sh still equals the snapshot, so a save in
# between wins and the next run migrates. Text reaches awk through the
# environment and the file on stdin: -v would read a backslash in a
# path or a line as an escape.
claude_token_flag_write() { # env.sh
  ctf_tmp="$1.sd13063.$$"
  ctf_snap="$1.sd13063.$$.read"
  ctf_new=$(claude_token_block_text) || return 1
  if (umask 077
      cat "$1" > "$ctf_snap" || exit 1
      # awk drops a line's bytes from a NUL on: such a file is not
      # rewritten here (sd:13126).
      tr -d '\000' < "$ctf_snap" | cmp -s - "$ctf_snap" || exit 1
      # 1 when the last byte is a newline: the copy ends as the file does.
      ctf_nl=$(tail -c 1 "$ctf_snap" | wc -l | tr -d ' ')
      CTF_OPEN=$CTB_OLD_OPEN CTF_CLOSE=$CTB_OLD_CLOSE CTF_NEW=$ctf_new CTF_NL=$ctf_nl awk '
        BEGIN {
          n = split(ENVIRON["CTF_NEW"], new, "\n")
          start = new[1]; end = new[n]
          for (i = 1; i <= n; i++) {
            if (index(new[i], "_cc_x=1; set +x")) new_o = new[i]
            if (index(new[i], "|| set -x; unset _cc_x")) new_c = new[i]
          }
          if (new_o == "" || new_c == "") { bad = 1; exit 1 }
        }
        { line = $0 }
        $0 == start { if (seen != 0) bad = 1; seen = 1 }
        $0 == ENVIRON["CTF_OPEN"] { if (seen != 1) bad = 1; seen = 2; line = new_o }
        $0 == ENVIRON["CTF_CLOSE"] { if (seen != 2) bad = 1; seen = 3; line = new_c }
        $0 == end { if (seen != 3) bad = 1; seen = 4 }
        line == $0 && index($0, "__st_x=1; set +x") { bad = 1 }
        { printf "%s%s", (NR > 1 ? "\n" : ""), line }
        END {
          if (bad || seen != 4) exit 1
          if (ENVIRON["CTF_NL"] == 1) printf "\n"
        }' < "$ctf_snap" > "$ctf_tmp" || exit 1
      cmp -s "$ctf_snap" "$1") &&
      mv "$ctf_tmp" "$1"; then
    rm -f "$ctf_snap"
    return 0
  fi
  rm -f "$ctf_tmp" "$ctf_snap"
  return 1
}

# Turns the old one-line export, which read one item for every account, into
# the block, and changes no other line. The block's marker or a hand-written
# per-account read is ok. Any other CUSTOM_CLAUDE_CODE_OAUTH_TOKEN line is
# named by number only: it may hold a key, which no output shows.
claude_token_block() {
  ctb_env="$HOME/.config/shell/env.sh"
  [ -f "$ctb_env" ] || return 0
  # A hand-written block is left as it is. A read by email alone, with no
  # -a, is drift even under the marker: cswap.sh keys stores one item per
  # email and organization, and an older same-name item shadows it
  # (sd:9940). The stage prints the block to paste in its place.
  # shellcheck disable=SC2016 # the literal text of a hand-written read
  ctb_email=$(grep -nF 'claude-code-oauth-token-$' "$ctb_env" | grep -vE '[[:space:]]-a[[:space:]]' | cut -d: -f1 | tr '\n' ' ')
  if [ -n "$ctb_email" ]; then
    echo "  DIFFERS ~/.config/shell/env.sh line ${ctb_email% } reads the claude token by email alone — an older item of that name shadows the key cswap.sh keys stored for the organization; replace the block by hand with:"
    claude_token_block_text | sed 's/^/            /'
    unset ctb_env ctb_email
    return 0
  fi
  # The block before sd:13063 shared __st_x with the secrets load block
  # it sits inside and unset it: under set -u the load block's cleanup
  # then aborted env.sh. One open and one close flag line, in order,
  # inside one start and one end marker, are rewritten, and no other
  # line: the operator may have edited the block. Else it is named.
  ctb_s=$(grep -nxF '# >>> machine-setup: claude token per cswap account (sd:9905)' "$ctb_env" | cut -d: -f1 | tr '\n' ' ')
  ctb_e=$(grep -nxF '# <<< machine-setup: claude token per cswap account' "$ctb_env" | cut -d: -f1 | tr '\n' ' ')
  ctb_o=$(grep -nF '__st_x=1; set +x' "$ctb_env" | cut -d: -f1 | tr '\n' ' ')
  ctb_c=$(grep -nF 'set -x; unset __st_x' "$ctb_env" | cut -d: -f1 | tr '\n' ' ')
  if [ -n "$ctb_o" ]; then
    ctb_s=${ctb_s% } ctb_e=${ctb_e% } ctb_o=${ctb_o% } ctb_c=${ctb_c% }
    # The exact lines too: a hand-edited flag line is the operator's.
    ctb_xo=$(grep -nxF "$CTB_OLD_OPEN" "$ctb_env" | cut -d: -f1)
    ctb_xc=$(grep -nxF "$CTB_OLD_CLOSE" "$ctb_env" | cut -d: -f1)
    case "$ctb_s$ctb_e$ctb_o$ctb_c" in
      *' '*) ctb_ok= ;;
      *) ctb_ok=1 ;;
    esac
    if [ -n "$ctb_ok" ] && [ -n "$ctb_s" ] && [ -n "$ctb_e" ] && [ -n "$ctb_c" ] &&
        [ "$ctb_xo" = "$ctb_o" ] && [ "$ctb_xc" = "$ctb_c" ] &&
        [ "$ctb_s" -lt "$ctb_o" ] && [ "$ctb_o" -lt "$ctb_c" ] && [ "$ctb_c" -lt "$ctb_e" ]; then
      echo "  DIFFERS ~/.config/shell/env.sh lines $ctb_o and $ctb_c hold the old claude token block's flag, which aborts env.sh under set -u"
      ctb_real=$ctb_env
      while [ -L "$ctb_real" ]; do
        ctb_link=$(readlink "$ctb_real")
        case "$ctb_link" in
          /*) ctb_real=$ctb_link ;;
          *) ctb_real=$(dirname "$ctb_real")/$ctb_link ;;
        esac
      done
      run claude_token_flag_write "$ctb_real"
    else
      echo "  WARN    ~/.config/shell/env.sh line $ctb_o sets __st_x outside one machine-setup block — replace that block by hand with the one in local-machine-setup/stages/tooling.sh"
    fi
    unset ctb_env ctb_s ctb_e ctb_o ctb_c ctb_xo ctb_xc ctb_ok ctb_real ctb_link
    return 0
  fi
  # shellcheck disable=SC2016 # the literal text of a hand-written block
  if grep -qF '# >>> machine-setup: claude token per cswap account' "$ctb_env" ||
      grep -qF -- '-s "claude-code-oauth-token-$_cc_acct" -a "$_cc_org"' "$ctb_env"; then
    echo "  ok      ~/.config/shell/env.sh reads the claude token per account"
    return 0
  fi
  ctb_old=$(grep -nE "$CTB_OLD_ERE" "$ctb_env" | cut -d: -f1)
  ctb_any=$(grep -nE "$CTB_ANY_ERE" "$ctb_env" | cut -d: -f1 | tr '\n' ' ')
  if [ -n "$ctb_old" ] && [ "$ctb_any" = "$ctb_old " ]; then
    echo "  DIFFERS ~/.config/shell/env.sh line $ctb_old reads one claude token for every account"
    # A symlinked env.sh is changed in its target: a rename over the link
    # would leave a copy here and the managed file unchanged.
    # The [ -f ] above already failed for a dangling or looping link.
    ctb_real=$ctb_env
    while [ -L "$ctb_real" ]; do
      ctb_link=$(readlink "$ctb_real")
      case "$ctb_link" in
        /*) ctb_real=$ctb_link ;;
        *) ctb_real=$(dirname "$ctb_real")/$ctb_link ;;
      esac
    done
    run claude_token_block_write "$ctb_real"
  elif [ -n "$ctb_any" ]; then
    echo "  WARN    ~/.config/shell/env.sh line ${ctb_any% } sets CUSTOM_CLAUDE_CODE_OAUTH_TOKEN its own way — store the key with cswap.sh keys and replace the line with the block in local-machine-setup/stages/tooling.sh (edit by hand)"
  fi
  unset ctb_env ctb_email ctb_old ctb_any ctb_real ctb_link
}

# herdr's agent hooks, which cswap and local-herdr read agent state through
# (sd:11173). `herdr integration status` prints one line per integration:
# `<name>[ (experimental)]: current (vN) (<path>)`, `not installed (<path>)`
# or `outdated (vN < vM) (<path>)` (herdr 0.9.5). claude and codex are
# installed where their CLI is; any other one is reinstalled only when it
# is installed and not current, so an upgrade refreshes every hook in use.
herdr_integrations() {
  command -v herdr >/dev/null 2>&1 || return 0
  hi_rc=0
  hi_out=$(bound_step 60 herdr integration status 2>/dev/null) || hi_rc=$?
  if [ "$hi_rc" -ne 0 ] || ! printf '%s\n' "$hi_out" | grep -q ': '; then
    echo "  MISSING herdr integration status (read failed, exit $hi_rc; nothing installed)"
    return 0
  fi
  printf '%s\n' "$hi_out" | while IFS= read -r hi_line; do
    hi_name=${hi_line%%: *}
    hi_name=${hi_name% (experimental)}
    hi_state=${hi_line#*: }
    # A name goes to `herdr integration install` only in herdr's own shape.
    printf '%s\n' "$hi_name" | grep -qxE '[a-z][a-z0-9-]*' || continue
    case "$hi_state" in
      "current ("*)
        hi_ver=${hi_state#current (}
        echo "  ok      herdr integration $hi_name (${hi_ver%%)*})"
        ;;
      "not installed"*)
        case "$hi_name" in claude|codex) ;; *) continue ;; esac
        command -v "$hi_name" >/dev/null 2>&1 || continue
        echo "  MISSING herdr integration $hi_name"
        run bound_step 60 herdr integration install "$hi_name"
        ;;
      *)
        # `outdated (v9 < v11) (<path>)` gives `v9 < v11`; a state herdr
        # adds later is printed as it reads, less its path.
        case "$hi_state" in
          "outdated ("*) hi_why=${hi_state#outdated (}; hi_why=${hi_why%%)*} ;;
          *) hi_why=${hi_state% (/*} ;;
        esac
        echo "  DIFFERS herdr integration $hi_name ($hi_why); the new hook loads only in sessions started after the update"
        run bound_step 60 herdr integration install "$hi_name"
        ;;
    esac
  done
}

# The plugins and global skills a machine carries (sd:14732): the roster
# files common.<kind> and <profile>.<kind>, read like every manifest.
# agent_roster.py names each gap and asks for each install; EXTRA is a
# report, but a `!name` line of the profile's file removes one it names
# (sd:14742). With no roster file of the kind, nothing beyond the roster
# is reported. $2, when given, is a line on the
# roster of every machine. Skills install at the skills CLI pin the weekly
# skills update job holds; versions and updates are that job's.
agent_roster() { # kind, [line]
  ar_extra=--no-extra
  if [ -f "$PROFILE_DIR/common.$1" ] || [ -f "$PROFILE_DIR/$PROFILE.$1" ]; then ar_extra=; fi
  # .optional gates the opt-in tools (sd:11296); agent_roster.py reads it.
  ar_optional=$(manifest optional)
  ar_drops=$(profile_drops "$PROFILE" "$1")
  # shellcheck disable=SC2086 # one flag or none
  ar_rows=$({ manifest "$1"; [ -z "${2:-}" ] || printf '%s\n' "$2"; } \
    | AR_OPTIONAL="$ar_optional" AR_DROPS="$ar_drops" python3 "$DIR/agent_roster.py" "$1" $ar_extra) \
    || { echo "  DIFFERS $1 roster not checked (agent_roster.py failed)"; return 0; }
  # Names hold no space (agent_roster.py), so a marketplace in the
  # space-separated added or failed list matches whole.
  ar_added='' ar_failed=''
  printf '%s\n' "$ar_rows" | while IFS="$(printf '\t')" read -r ar_do ar_name ar_source ar_more; do
    case $ar_do in
      plugin|plugin-local)
        # plugin-local carries its checkout first (sd:14804): tabs collapse,
        # so the source, which may be empty, comes last.
        ar_dir=''
        [ "$ar_do" = plugin ] || { ar_dir=$ar_source; ar_source=$ar_more; }
        ar_market=${ar_name#*@}
        case " $ar_failed " in *" $ar_market "*)
          echo "  SKIP    plugin $ar_name not installed: marketplace $ar_market was not added"
          continue ;;
        esac
        # An empty source: the marketplace is here. Each is added once a run.
        case " $ar_added " in *" $ar_market "*) ar_source= ;; esac
        if [ -n "$ar_source" ]; then
          if run_ok bound_step 300 claude plugin marketplace add "$ar_source"; then
            ar_added="$ar_added $ar_market"
          else
            ar_failed="$ar_failed $ar_market"
            continue
          fi
        fi
        if [ -z "$ar_dir" ]; then
          run bound_step 600 claude plugin install -s user "$ar_name"
        else
          run bound_step 600 env -C "$ar_dir" claude plugin install -s local "$ar_name"
        fi
        ;;
      skill)
        case $ar_source in aws:*) ar_tool=aws ;; *) ar_tool=npx ;; esac
        if ! command -v "$ar_tool" >/dev/null 2>&1; then
          echo "  SKIP    skill $ar_name not installed: no $ar_tool on PATH"
        elif [ "$ar_tool" = npx ]; then
          run bound_step 600 env DISABLE_TELEMETRY=1 npx -y skills@1.11.0 add "$ar_source" -g -y -s "$ar_name"
        else
          aws_skill_add "$ar_name" "${ar_source#aws:}"
        fi
        ;;
      remove-plugin) run bound_step 300 claude plugin uninstall -s user "$ar_name" ;;
      remove-skill)
        case $ar_source in aws) ar_tool=aws ;; *) ar_tool=npx ;; esac
        if ! command -v "$ar_tool" >/dev/null 2>&1; then
          echo "  SKIP    skill $ar_name not removed: no $ar_tool on PATH"
        elif [ "$ar_tool" = npx ]; then
          run bound_step 300 env DISABLE_TELEMETRY=1 npx -y skills@1.11.0 remove -g -y "$ar_name"
        else
          run bound_step 300 aws agent-toolkit remove-skill --skill-name "$ar_name" --no-cli-pager
        fi
        ;;
      ?*) printf '%s\n' "$ar_do" ;;
    esac
  done
}

# One AWS Agent Toolkit skill, signed in as the roster line's profile. A
# refusal (a profile that cannot sign in) is FAILED, and MISSING carries
# the CLI's last line, cut to printable text; bound_step's own [step]
# line goes to stderr on a failure, so it is left out.
aws_skill_add() { # skill, profile
  if [ "$APPLY" -ne 1 ]; then
    try_run env AWS_PROFILE="$2" aws agent-toolkit add-skill --skill-name "$1" --no-cli-pager
    return 0
  fi
  as_rc=0
  as_out=$(bound_step 600 env AWS_PROFILE="$2" aws agent-toolkit add-skill \
    --skill-name "$1" --no-cli-pager 2>&1 </dev/null) || as_rc=$?
  [ "$as_rc" -ne 0 ] || return 0
  note_failure "env AWS_PROFILE=$2 aws agent-toolkit add-skill --skill-name $1" "$as_rc"
  as_last=$(printf '%s\n' "$as_out" | LC_ALL=C tr -cd '[:print:]\n' | sed -e '/^\[step [0-9:]*\] /d' -e '/^[[:space:]]*$/d' | tail -1)
  echo "  MISSING skill $1: $(printf '%.160s' "$as_last")"
}

stage_tooling() {
  echo "== tooling"
  sd_settings
  claude_token_block
  if command -v fnm >/dev/null 2>&1; then
    have=$(fnm ls 2>/dev/null || :)
    for v in $(node_versions); do
      case "$have" in
        *"v$v."*) echo "  ok      node $v (fnm)" ;;
        *)
          echo "  MISSING node $v (fnm)"
          run fnm install "$v"
          ;;
      esac
    done
    if pins=$(node_pins); then
      printf '%s\n' "$pins" | while read -r pv pr; do
        [ -n "$pv" ] || continue
        if node_pin_have "$have" "$pv"; then
          echo "  ok      node $pv (fnm, pinned by $pr/.node-version)"
        else
          echo "  MISSING node $pv (fnm, pinned by $pr/.node-version)"
          run fnm install "$pv"
        fi
      done
    else
      echo "  SKIP    node pins: sd-db repo list --managed failed"
    fi
    node_link
  else
    echo "  SKIP    fnm not installed (brew stage provides it)"
  fi
  # A package is present when npm ls prints its path; npm's exit code says
  # neither way: npm 10 exits 0 on a miss, npm 11 exits 1 for a present
  # package in a tree with problems. Any other code is a failed probe.
  npm_pkgs=$(manifest npm)
  if [ -z "$npm_pkgs" ]; then
    :
  elif ! nb=$(brew_node_bin); then
    echo "  MISSING npm (none from a Homebrew node formula in the brew manifest; the brew stage installs it)"
  else
    # The keg's bin first, in a subshell: npm is a `#!/usr/bin/env node`
    # script, and a node@<major> is keg-only, so `env` would find fnm's node
    # or none.
    (
      PATH="$nb:$PATH"
      for p in $npm_pkgs; do
        np_rc=0
        np_out=$(bound_step 60 npm ls -g --depth=0 --parseable "$p" 2>/dev/null) || np_rc=$?
        if [ "$np_rc" -gt 1 ]; then
          note_failure "npm ls -g $p: presence unknown, nothing installed" "$np_rc"
        elif printf '%s\n' "$np_out" | grep -q .; then
          echo "  ok      npm $p"
        else
          echo "  MISSING npm $p"
          run bound_step 600 npm install -g "$p"
        fi
      done
    )
  fi
  # Xcode ships without the Metal compiler; a formula built with custom
  # kernels (omlx) fails without it. Every profile that installs Xcode
  # (App Store id 497799835) gets the component.
  if manifest mas | grep -q '^497799835[[:space:]]'; then
    if ! bound_step 60 xcodebuild -version >/dev/null 2>&1; then
      echo "  SKIP    Metal toolchain: xcodebuild fails (Xcode not installed yet, or not selected: sudo xcode-select -s /Applications/Xcode.app)"
    elif bound_step 60 xcrun metal --version >/dev/null 2>&1; then
      echo "  ok      Metal toolchain"
    else
      echo "  MISSING Metal toolchain (xcodebuild -downloadComponent MetalToolchain, about 840 MB)"
      run bound_step 1800 xcodebuild -downloadComponent MetalToolchain
    fi
  fi
  if command -v rtk >/dev/null 2>&1; then
    if [ -f "$HOME/.claude/settings.json" ] && grep -q 'rtk' "$HOME/.claude/settings.json" 2>/dev/null; then
      echo "  ok      rtk hook present in ~/.claude/settings.json"
    else
      echo "  MISSING rtk hook in ~/.claude/settings.json"
      run rtk init -g
    fi
    if [ -f "$HOME/.gemini/hooks/rtk-hook-gemini.sh" ]; then
      echo "  ok      rtk hook present for Gemini CLI"
    else
      echo "  MISSING rtk hook for Gemini CLI"
      run rtk init -g --gemini
    fi
    # rtk warns "No hook installed" unless the Claude hook is its bare form;
    # ours is guarded (sd:9714), so the warning is false. Turn it off in
    # rtk's config, never by `rtk init -g`: that adds an unguarded hook
    # (sd:13212). rtk names its config file on the first line of `rtk config`.
    rtk_toml=$(rtk config 2>/dev/null | sed -n '1s/^Config: //p')
    case $rtk_toml in
      /*)
        gap=$(python3 "$DIR/claude_settings.py" rtk-missing "$rtk_toml" 2>/dev/null) \
          || gap="DIFFERS rtk config not checked"
        case $gap in
          '') echo "  ok      rtk [hooks] suppress_hook_warning" ;;
          DIFFERS*) echo "  $gap" ;;
          *)
            case $gap in MISSING*) echo "  MISSING rtk [hooks] suppress_hook_warning" ;;
              *) echo "  STALE   rtk [hooks] suppress_hook_warning" ;; esac
            if run_ok backup_file "$rtk_toml"; then
              run python3 "$DIR/claude_settings.py" rtk-merge "$rtk_toml"
            fi
            ;;
        esac
        ;;
      *) echo "  SKIP    rtk config names no config file" ;;
    esac
    # No codex branch, deliberately. rtk has no hook for Codex — `rtk init -g
    # --codex` writes only prose: its own ~/.codex/RTK.md plus an `@RTK.md`
    # include in AGENTS.md. local-agent-prompt already distributes the RTK
    # section of prompt/shared.md into that same AGENTS.md, so the two
    # collided: rtk's `## Verification` is an install-check while shared.md's
    # `# Verification` is the verification discipline, and codex was handed
    # both under one heading.
    #
    # It also recurred. The old guard here was "does ~/.codex/RTK.md exist",
    # so deleting the duplicate made this stage recreate it on the next run.
    # Twice in one day. The other two branches guard on a hook file and are
    # kept: the hook is the part that does work no prompt text can.
    echo "  ok      codex RTK instructions come from prompt/shared.md (see local-agent-prompt)"
  else
    echo "  SKIP    rtk not installed"
  fi
  herdr_integrations
  # The Claude Code HUD, on every profile: the claude-hud plugin, on every
  # machine's plugin roster, a statusLine that runs local-statusline, which
  # wraps the plugin, and the plugin's display options in
  # ~/.claude/plugins/claude-hud/config.json.
  # Each gap prints MISSING so --fail-on-drift sees it. The config is seeded
  # from local-statusline's example only when nothing is at that path, so an
  # operator's own config is never overwritten (sd:2929), except that the
  # speed readout is switched off (sd:6069).
  if command -v claude >/dev/null 2>&1; then
    agent_roster plugin "claude-hud@claude-hud jarrodwatts/claude-hud"
    hud_config="$HOME/.claude/plugins/claude-hud/config.json"
    if [ -e "$hud_config" ] || [ -L "$hud_config" ]; then
      echo "  ok      claude-hud config"
    else
      echo "  MISSING claude-hud config"
      if run_ok mkdir -p "${hud_config%/*}"; then
        run cp -n "$ROOT/local-statusline/claude-hud.config.example.json" "$hud_config"
      fi
    fi
    # Two options are kept in an existing config too, on every profile: the
    # speed readout (`out: N tok/s`) stays off (sd:6069) and the model's
    # effort level stays on (sd:13970; the plugin's default is off). Every
    # other option stays as the operator set it.
    if [ -f "$hud_config" ]; then
      if hud_gaps=$(python3 "$DIR/claude_settings.py" hud-missing "$hud_config" 2>/dev/null); then
        if [ -n "$hud_gaps" ]; then
          printf '%s\n' "$hud_gaps" | sed 's/^/  DIFFERS claude-hud /'
          run python3 "$DIR/claude_settings.py" hud-merge "$hud_config"
        fi
      else
        echo "  DIFFERS claude-hud config is not a JSON object with a display object; not checked"
      fi
    fi
    if [ ! -f "$HOME/.claude/settings.json" ]; then
      echo "  SKIP    statusLine not set (no ~/.claude/settings.json; start claude once)"
    elif grep -q 'local-statusline/statusline.sh render' "$HOME/.claude/settings.json" 2>/dev/null; then
      echo "  ok      statusLine -> local-statusline"
    else
      echo "  MISSING statusLine -> local-statusline"
      run sh "$ROOT/local-statusline/statusline.sh" install
    fi
    # The settings baseline in claude_settings.py, the same on every machine:
    # deny rules (secret reads, GitHub issues, claude-mem work state), no
    # attribution lines, the `sd today` hook, the checkout_guard.py hook
    # (sd:6001), the readonly_guard.py hook (sd:14690), the rtk hook guarded off in builders (sd:9714),
    # UV_CACHE_DIR, the sessions' own uv cache (sd:9848),
    # and DISABLE_AUTOUPDATER (the
    # weekly `brew upgrade --cask --greedy` moves the claude-code@latest
    # cask). It adds missing entries after a
    # backup and never touches the operator's own.
    # On the hub the baseline adds the OTel export to genai-traces (sd:6944);
    # telemetry_endpoint reads the one endpoint codex gets too.
    telemetry_endpoint
    if [ -f "$HOME/.claude/settings.json" ]; then
      # shellcheck disable=SC2086 # TELEMETRY_OTEL is empty, --otel-off or --otel and three words
      if gaps=$(python3 "$DIR/claude_settings.py" missing "$HOME/.claude/settings.json" $TELEMETRY_OTEL 2>/dev/null); then
        if [ -z "$gaps" ]; then
          echo "  ok      settings.json baseline"
        else
          printf '%s\n' "$gaps" | sed -e 's/^STALE /  STALE   settings.json /' -e t -e 's/^/  MISSING settings.json /'
          if run_ok backup_file "$HOME/.claude/settings.json"; then
            # shellcheck disable=SC2086
            run python3 "$DIR/claude_settings.py" merge "$HOME/.claude/settings.json" $TELEMETRY_OTEL
          fi
        fi
      else
        echo "  DIFFERS settings.json is not valid JSON; baseline not checked"
      fi
    fi
  else
    # Claude Code is the claude-code@latest cask on every profile, so a
    # machine without it is drift, not a SKIP (sd:4738). The brew stage
    # installs what the profile lists; this names the gap for status.
    echo "  MISSING claude (brew install --cask claude-code@latest)"
  fi
  # The prod ports readonly_guard.py keeps to reads, from `sdm status` where
  # it answers; a bad read keeps the file (sd:14800).
  ro_targets="$CONFIG_DIR/readonly-targets.json"
  if [ -f "$ro_targets" ]; then
    ro_apply=; [ "$APPLY" -ne 1 ] || ro_apply=--apply
    python3 "$DIR/sdm_ports.py" "$ro_targets" ${ro_apply:+"$ro_apply"} </dev/null ||
      note_failure "sdm_ports.py $ro_targets" "$?"
  fi
  agent_roster skill
  # sd is the one work-state store, so claude-mem's own stays off
  # (sd:5995); its default is on. The plugin writes this file on its first
  # run, and a machine without it has no claude-mem to switch off.
  # Opt-in (sd:11296) governs installing claude-mem; this switch installs
  # nothing, so it holds on every profile.
  claude_mem="$HOME/.claude-mem/settings.json"
  if [ -f "$claude_mem" ]; then
    self_update_json "$claude_mem" CLAUDE_MEM_WORK_STATE_ENABLED '"false"'
  else
    echo "  SKIP    no $claude_mem (claude-mem not set up)"
  fi
  # Codex on the hub exports its logs to the same endpoint, prompts left out
  # (sd:6944). The [otel] table is the source's: another one is replaced.
  codex_toml="$HOME/.codex/config.toml"
  if [ -n "$TELEMETRY_OFF" ] && command -v codex >/dev/null 2>&1 && [ -f "$codex_toml" ]; then
    gap=$(python3 "$DIR/claude_settings.py" codex-missing "$codex_toml" --off 2>/dev/null) \
      || gap="DIFFERS codex config.toml does not read; [otel] not checked"
    case $gap in
      '') echo "  ok      codex config.toml [otel] (telemetry off)" ;;
      DIFFERS*) echo "  $gap" ;;
      *)
        echo "  STALE   codex config.toml [otel] (telemetry off)"
        if run_ok backup_file "$codex_toml"; then
          run python3 "$DIR/claude_settings.py" codex-merge "$codex_toml" --off
        fi
        ;;
    esac
  elif [ -n "$TELEMETRY_ENDPOINT" ] && command -v codex >/dev/null 2>&1 && [ -f "$codex_toml" ]; then
    gap=$(python3 "$DIR/claude_settings.py" codex-missing "$codex_toml" "$TELEMETRY_ENDPOINT" "$TELEMETRY_PROTOCOL" 2>/dev/null) \
      || gap="DIFFERS codex config.toml does not read; [otel] not checked"
    case $gap in
      '') echo "  ok      codex config.toml [otel]" ;;
      DIFFERS*) echo "  $gap" ;;
      *)
        case $gap in MISSING*) echo "  MISSING codex config.toml [otel]" ;; *) echo "  STALE   codex config.toml [otel]" ;; esac
        if run_ok backup_file "$codex_toml"; then
          run python3 "$DIR/claude_settings.py" codex-merge "$codex_toml" "$TELEMETRY_ENDPOINT" "$TELEMETRY_PROTOCOL"
        fi
        ;;
    esac
  fi
  # opencode gets the same secret-read denies as a top-level permission.read
  # block, inserted as text so the operator's comments stay. A file with its
  # own top-level permission block is reported, not edited. Codex has no user
  # layer for this: its deny_read lives in the root-owned requirements.toml.
  opencode_json="${XDG_CONFIG_HOME:-$HOME/.config}/opencode/opencode.json"
  if command -v opencode >/dev/null 2>&1 && [ -f "$opencode_json" ]; then
    if gaps=$(python3 "$DIR/claude_settings.py" opencode-missing "$opencode_json" 2>/dev/null); then
      case $gaps in
        '') echo "  ok      opencode.json read denies" ;;
        has*) echo "  DIFFERS opencode.json $gaps" ;;
        *)
          printf '%s\n' "$gaps" | sed 's/^/  MISSING opencode.json /'
          if run_ok backup_file "$opencode_json"; then
            run python3 "$DIR/claude_settings.py" opencode-merge "$opencode_json"
          fi
          ;;
      esac
    else
      echo "  DIFFERS opencode.json does not parse; read denies not checked"
    fi
  fi
  if command -v duti >/dev/null 2>&1; then
    # duti -x only answers for file extensions; URL-scheme handlers have to
    # be read back from the LaunchServices store.
    # LaunchServices stores the bundle id lower-cased, hence -i.
    mh=$(mailto_handler)
    if defaults read com.apple.LaunchServices/com.apple.launchservices.secure LSHandlers 2>/dev/null \
       | grep -B2 'LSHandlerURLScheme = .*mailto' | grep -qiF "\"$mh\""; then
      echo "  ok      mailto handler is $mh"
    else
      echo "  DIFFERS mailto handler is not $mh"
      run duti -s "$mh" mailto:
    fi
  else
    echo "  SKIP    duti not installed (it is in common.brew)"
  fi
}
