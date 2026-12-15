# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the release stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# Tools from an upstream GitHub release archive, for a machine where brew
# builds them from source (sd:4853). A .release line is
# `<bins> <owner/repo> <asset> [<tag>]`: <bins> a comma list of the
# executables to take from the archive, the first naming the entry; <asset>
# the archive's name, where {version} is the tag less a leading v and {tag}
# the tag, or a bare executable's name when <bins> names one bin (herdr
# publishes one, sd:6439); <tag> pins the entry, and the upgrade sweep moves only unpinned
# ones. An entry is ok when each bin is in RELEASE_BIN and its record names
# its tag, owner/repo and asset. A record an older version wrote holds the
# tag alone, so that entry reinstalls once (sd:4916).
stage_release() {
  echo "== release"
  rel=$(manifest release)
  if [ -z "$rel" ]; then
    echo "  no release tools in this profile"
    return 0
  fi
  printf '%s\n' "$rel" | release_conflicts | while read -r rs_bin rs_n rs_lines; do
    note_failure "release: $rs_n lines take $rs_bin ($rs_lines); keep one, with a !<name> line in the profile's .release for common's; none installs until then" 1
  done
  rs_bad=$(printf '%s\n' "$rel" | release_conflicts names)
  printf '%s\n' "$rel" | while IFS= read -r line; do
    if ! release_parse "$line"; then
      note_failure "release: cannot read the line '$line' (want <bins> <owner/repo> <asset .tar.gz|.tgz|.zip, or a bare executable for one bin> [<tag>])" 1
      continue
    fi
    ! printf '%s\n' "$rs_bad" | grep -qxF "$rl_name" || continue
    read -r rs_have rs_src <<EOF
$(release_record "$rl_name")
EOF
    rs_gone=$(release_missing_bins "$rl_bins")
    if [ -n "$rs_gone" ]; then
      echo "  MISSING release $rl_name (no $rs_gone in $RELEASE_BIN)"
    elif [ -z "$rs_have" ]; then
      echo "  MISSING release $rl_name (no tag recorded)"
    elif [ -n "$rl_tag" ] && [ "$rs_have" != "$rl_tag" ]; then
      echo "  DIFFERS release $rl_name $rs_have, pinned $rl_tag"
    elif [ "$rs_src" != "$rl_repo $rl_asset" ]; then
      echo "  DIFFERS release $rl_name $rs_have from ${rs_src:-no recorded source}, now $rl_repo $rl_asset"
    else
      echo "  ok      release $rl_name $rs_have"
      continue
    fi
    run release_install "$rl_name" "$rl_bins" "$rl_repo" "$rl_asset" "$rl_tag"
  done
}

# Each bin that two or more .release lines on stdin take, as
# `<bin> <count> '<line>' and '<line>'...`; with `names`, the entry name of
# each such line, once. Such lines write one bin, and lines of one name read
# one record, so each run would install one over the other. Neither may be
# taken for the profile's choice: the stage and the sweep act on none of
# them, and the bins and record already there stay (sd:4942).
release_conflicts() { # [names]
  awk -v q="'" -v names="${1:-}" '
    { first[NR] = $1; sub(/,.*/, "", first[NR]); nb = split($1, b, ",")
      for (j = 1; j <= nb; j++) {
        if (own[NR, b[j]]++) continue
        if (!(b[j] in c)) o[++k] = b[j]
        c[b[j]]++; l[b[j]] = (c[b[j]] > 1 ? l[b[j]] " and " : "") q $0 q; bins[NR] = bins[NR] " " b[j]
      } }
    END {
      if (names == "") { for (i = 1; i <= k; i++) if (c[o[i]] > 1) print o[i], c[o[i]], l[o[i]]; exit }
      for (r = 1; r <= NR; r++) { nb = split(bins[r], b, " ")
        for (j = 1; j <= nb; j++) if (c[b[j]] > 1) { if (!seen[first[r]]++) print first[r]; break } }
    }'
}

# Splits one .release line into rl_bins, rl_repo, rl_asset, rl_tag and
# rl_name, or fails on a line of another shape. Each part lands in a path, a
# URL or a sed replacement, so each keeps to characters those take as written.
release_parse() { # line
  rl_tag=""; rl_extra=""
  read -r rl_bins rl_repo rl_asset rl_tag rl_extra <<EOF
$1
EOF
  rl_name=${rl_bins%%,*}
  [ -n "$rl_asset" ] && [ -z "$rl_extra" ] || return 1
  case ",$rl_bins," in *,,*|*,.,*|*,..,*|*[!A-Za-z0-9._,-]*) return 1 ;; esac
  case "$rl_repo" in */*/*|/*|*/|.*|*/.*|*[!A-Za-z0-9._/-]*) return 1 ;; ?*/?*) ;; *) return 1 ;; esac
  case "$rl_asset" in
    *[!A-Za-z0-9._{}+-]*) return 1 ;;
    *.tar.gz|*.tgz|*.zip) ;;
    *) case "$rl_bins" in *,*) return 1 ;; esac ;;  # a bare executable is one bin
  esac
  [ -z "$rl_tag" ] || release_tag_ok "$rl_tag"
}

release_tag_ok() { # tag
  case "$1" in ''|.|..|*[!A-Za-z0-9._+-]*) return 1 ;; esac
}

# The record of an entry, `<tag> <owner/repo> <asset>`, or nothing.
release_record() { # name
  cat "$RELEASE_STATE/$1.tag" 2>/dev/null || :
}

# The bins of a comma list that are not an executable file in RELEASE_BIN.
release_missing_bins() { # bins
  for rb_b in $(printf '%s\n' "$1" | tr ',' ' '); do
    [ -f "$RELEASE_BIN/$rb_b" ] && [ -x "$RELEASE_BIN/$rb_b" ] || printf '%s\n' "$rb_b"
  done | tr '\n' ' ' | sed 's/ $//'
}

# The tag GitHub's latest-release redirect names. An answer that names no
# release tag is unknown, not a tag, and fails. A failed read is tried
# three times, 15 s apart: the network times out for a while after wake
# (sd:8764).
release_latest() { # owner/repo
  for rlt_try in 1 2 3; do
    rlt_url=$(curl -fsS --max-time 30 -o /dev/null -w '%{redirect_url}' "$RELEASE_BASE/$1/releases/latest" </dev/null) && break
    [ "$rlt_try" -lt 3 ] || return 1
    sleep 15
  done
  case "$rlt_url" in */releases/tag/?*) ;; *) return 1 ;; esac
  rlt_tag=${rlt_url##*/releases/tag/}
  release_tag_ok "$rlt_tag" || return 1
  printf '%s\n' "$rlt_tag"
}

# Installs an entry's bins at TAG, else at the latest tag, then records the
# tag, owner/repo and asset. Run through run_ok or a condition, where set -e is off, so each step
# checks its own result. No bin moves into RELEASE_BIN before every bin is
# found and copied beside its place; the old record goes before the first
# move and the new one comes last, so a run that stops between them leaves
# the entry MISSING for the next run.
release_install() { # name, bins, owner/repo, asset, [tag]
  ri_tag=$5
  if [ -z "$ri_tag" ] && ! ri_tag=$(release_latest "$3"); then
    echo "  release $1: no latest release tag at $RELEASE_BASE/$3/releases/latest"
    return 1
  fi
  ri_tmp=$(mktemp -d) || return 1
  ri_rc=0
  release_fetch "$1" "$2" "$3" "$4" "$ri_tag" || ri_rc=$?
  rm -rf "$ri_tmp"
  return "$ri_rc"
}

release_fetch() { # name, bins, owner/repo, asset, tag (into $ri_tmp)
  rf_asset=$(printf '%s\n' "$4" | sed -e "s/{version}/${5#v}/g" -e "s/{tag}/$5/g")
  rf_url="$RELEASE_BASE/$3/releases/download/$5/$rf_asset"
  if ! curl -fsSL --max-time 600 -o "$ri_tmp/$rf_asset" "$rf_url" </dev/null; then
    echo "  release $1: cannot download $rf_url"
    return 1
  fi
  # A checksum file that is not there is a release that publishes none; one
  # that could not be read is unknown, and installs nothing.
  if ! rf_code=$(curl -sSL --max-time 60 -o "$ri_tmp/sum" -w '%{http_code}' "$rf_url.sha256" </dev/null); then
    echo "  release $1: cannot read $rf_url.sha256; not installed"
    return 1
  fi
  case "$rf_code" in
    200)
      rf_want=$(awk 'NR == 1 { print tolower($1) }' "$ri_tmp/sum")
      rf_have=$(shasum -a 256 "$ri_tmp/$rf_asset" | awk '{ print $1 }')
      if [ "${#rf_want}" -ne 64 ] || [ "$rf_want" != "$rf_have" ]; then
        echo "  release $1: checksum mismatch for $rf_asset (got $rf_have, published ${rf_want:-nothing}); not installed"
        return 1
      fi ;;
    404) echo "  release $1: no checksum published for $rf_asset; not verified" ;;
    *)
      echo "  release $1: $rf_url.sha256 answered $rf_code; not installed"
      return 1 ;;
  esac
  mkdir "$ri_tmp/x" || return 1
  case "$rf_asset" in
    *.zip)
      if command -v unzip >/dev/null 2>&1; then
        unzip -q "$ri_tmp/$rf_asset" -d "$ri_tmp/x" </dev/null
      else
        ditto -x -k "$ri_tmp/$rf_asset" "$ri_tmp/x"
      fi ;;
    *.tar.gz|*.tgz) tar -xzf "$ri_tmp/$rf_asset" -C "$ri_tmp/x" ;;
    *) cp "$ri_tmp/$rf_asset" "$ri_tmp/x/$2" && chmod 755 "$ri_tmp/x/$2" ;;
  esac || { echo "  release $1: cannot unpack $rf_asset"; return 1; }
  rf_bins=$(printf '%s\n' "$2" | tr ',' ' ')
  for rf_b in $rf_bins; do
    find "$ri_tmp/x" -type f -name "$rf_b" -perm -100 > "$ri_tmp/path.$rf_b" || return 1
    rf_n=$(grep -c '^' "$ri_tmp/path.$rf_b" || :)
    if [ "$rf_n" -ne 1 ]; then
      echo "  release $1: $rf_asset holds $rf_n executable file(s) named $rf_b; want 1"
      return 1
    fi
    if [ -d "$RELEASE_BIN/$rf_b" ]; then
      echo "  release $1: $RELEASE_BIN/$rf_b is a folder; not replaced"
      return 1
    fi
  done
  mkdir -p "$RELEASE_BIN" || return 1
  # A copy an interrupted run left beside its place goes first.
  for rf_b in $rf_bins; do
    rm -f "$RELEASE_BIN/.$rf_b.release."*
    if ! cp "$(cat "$ri_tmp/path.$rf_b")" "$RELEASE_BIN/.$rf_b.release.$$" \
        || ! chmod 755 "$RELEASE_BIN/.$rf_b.release.$$"; then
      for rf_c in $rf_bins; do rm -f "$RELEASE_BIN/.$rf_c.release.$$"; done
      echo "  release $1: cannot copy $rf_b into $RELEASE_BIN"
      return 1
    fi
  done
  # The record goes before the first bin moves: a run that stops between two
  # moves, or before the record, leaves the entry MISSING, never ok over a
  # mix of two tags' bins, pinned or not (sd:4853, lane round 1).
  if ! rm -f "$RELEASE_STATE/$1.tag"; then
    for rf_c in $rf_bins; do rm -f "$RELEASE_BIN/.$rf_c.release.$$"; done
    echo "  release $1: cannot remove its tag record; nothing moved"
    return 1
  fi
  for rf_b in $rf_bins; do
    if ! mv -f "$RELEASE_BIN/.$rf_b.release.$$" "$RELEASE_BIN/$rf_b"; then
      for rf_c in $rf_bins; do rm -f "$RELEASE_BIN/.$rf_c.release.$$"; done
      echo "  release $1: cannot move $rf_b into place; no tag recorded"
      return 1
    fi
  done
  { mkdir -p "$RELEASE_STATE" && printf '%s %s %s\n' "$5" "$3" "$4" > "$RELEASE_STATE/$1.tag.new" \
      && mv -f "$RELEASE_STATE/$1.tag.new" "$RELEASE_STATE/$1.tag"; } || return 1
  echo "  installed release $1 $5"
}

# The profile the upgrade sweep reads the .release entries of: resolved as
# doctor does, without load_profile's exit, so a machine with no usable
# profile still gets its brew and App Store sweep.
release_profile() {
  [ -d "$PROFILE_DIR" ] || return 1
  doctor_profile
  [ -n "$PROFILE" ] && known_profiles | grep -qxF "$PROFILE"
}

# Each unpinned entry whose latest tag is not the one recorded, as
# `<name> <recorded> <latest> <line>`, and each whose latest tag could not be
# read, or whose line could not be, as `<name> unknown`; then fails when
# there was one of those. A here-document, not a pipe, so $rlo_rc survives.
release_outdated() {
  release_profile || return 0
  rlo_rc=0
  rlo_rel=$(manifest release)
  [ -n "$rlo_rel" ] || return 0
  rlo_bad=$(printf '%s\n' "$rlo_rel" | release_conflicts names)
  for rlo_name in $rlo_bad; do
    printf '%s unknown\n' "$rlo_name"; rlo_rc=1
  done
  while IFS= read -r rlo_line; do
    if ! release_parse "$rlo_line"; then
      printf '%s unknown\n' "${rlo_line%%[[:space:]]*}"; rlo_rc=1; continue
    fi
    ! printf '%s\n' "$rlo_bad" | grep -qxF "$rl_name" || continue
    [ -z "$rl_tag" ] || continue
    if ! rlo_new=$(release_latest "$rl_repo"); then
      printf '%s unknown\n' "$rl_name"; rlo_rc=1; continue
    fi
    rlo_have=$(release_record "$rl_name")
    rlo_have=${rlo_have%% *}
    [ "$rlo_new" = "$rlo_have" ] || printf '%s %s %s %s\n' "$rl_name" "${rlo_have:-none}" "$rlo_new" "$rlo_line"
  done <<EOF
$rlo_rel
EOF
  return "$rlo_rc"
}

# The names of the unpinned .release entries, space-separated; nothing read
# from the network.
release_unpinned() {
  release_profile || return 0
  manifest release | while IFS= read -r ru_line; do
    if release_parse "$ru_line"; then
      [ -n "$rl_tag" ] || printf '%s\n' "$rl_name"
    fi
  done | tr '\n' ' ' | sed 's/ $//'
}

# The upgrade sweep's .release half: each unpinned entry moves to its latest
# tag. Adds `release <name>` to $failed for a tag it could not read or install.
# A dry run reads no tag, as the brew half reads nothing: it names the
# entries it would check.
release_sweep() {
  if [ "$APPLY" -ne 1 ]; then
    rsw=$(release_unpinned)
    [ -z "$rsw" ] || echo "  [dry-run] release: check the latest tag of $rsw"
    return 0
  fi
  rsw=$(release_outdated) || :
  [ -n "$rsw" ] || return 0
  while read -r rsw_name rsw_old rsw_new rsw_line; do
    if [ "$rsw_old" = unknown ]; then
      echo "  FAILED  release $rsw_name: no latest release tag, a line of another shape, or a bin another line takes too"
      failed="$failed, release $rsw_name"
    elif release_parse "$rsw_line" \
        && release_install "$rl_name" "$rl_bins" "$rl_repo" "$rl_asset" "$rsw_new" </dev/null; then
      echo "  upgraded release $rsw_name $rsw_old -> $rsw_new"
    else
      failed="$failed, release $rsw_name"
    fi
  done <<EOF
$rsw
EOF
}
