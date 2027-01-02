# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the repos stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

stage_repos() {
  echo "== repos"
  if [ -x "$ROOT/local-repo-sync/repo-sync.sh" ]; then
    if [ "$APPLY" -eq 1 ]; then
      # repo-sync-nightly pulls the fleet; a second pull here paged twice
      # and logged every diffstat (sd:8278). Sync only what check reports:
      # a missing checkout or a changed origin.
      rs_out=$("$ROOT/local-repo-sync/repo-sync.sh" check) || {
        printf '%s\n' "$rs_out" | sed 's/^/  /'
        # The pipe hides the tool's exit status; the braces keep it (sd:3543).
        { "$ROOT/local-repo-sync/repo-sync.sh" sync || note_failure "repo-sync.sh sync" "$?"; } | sed 's/^/  /'
        rs_out=
      }
      [ -z "$rs_out" ] || printf '%s\n' "$rs_out" | sed 's/^/  /'
    else
      # `check`, not `list`: list prints the configured fleet without looking
      # at disk, so it could not tell a missing checkout from a present one
      # and the stage sat outside the drift count. check is read-only and
      # touches no network — a repo that is merely behind still reports ok.
      "$ROOT/local-repo-sync/repo-sync.sh" check | sed 's/^/  /' || :
    fi
  else
    echo "  local-repo-sync missing from the repo"
  fi
  [ -n "$CONFIG_SYNCED" ] || config_clone
  local_blocks
  work_identity
  leak_guards
  sys_plugin
}

# Commits in the work checkouts carry the work name and address (sd:13353).
# <config>/machine-setup/work.gitconfig holds that [user] block; each folder
# in MACHINE_SETUP_WORK_GITDIRS gets a global includeIf "gitdir:<folder>"
# naming it, and an include of that file for a folder no longer listed is
# removed. A checkout's own user.name or user.email shadows the include,
# so --apply drops one that differs, only once the include is in place.
# git matches by git directory, so the stage asks git for each checkout
# below the folder and each linked worktree, and writes only config below it. The global file is the tracked
# .gitconfig dotfile: 'capture --apply' keeps the new lines. Folders are
# space-separated, ~/-relative or absolute, and hold no space or newline.
work_identity() {
  wi_file="$SYSTEM_TOOLS_CONFIG/machine-setup/work.gitconfig"
  # shellcheck disable=SC2088 # a literal ~ for git to expand
  case $wi_file in
    "$HOME"/*) wi_path="~/${wi_file#"$HOME"/}" ;;
    *) wi_path=$wi_file ;;
  esac
  wi_list=
  for wi_dir in ${MACHINE_SETUP_WORK_GITDIRS:-}; do wi_list="$wi_list ${wi_dir%/}/"; done
  # Our includes for folders no longer listed: clearing the opt-in must
  # stop the identity, not only the checks (sd:13353 review).
  wi_inc=$(git config --global --get-regexp '^includeif\.gitdir:.*\.path$' </dev/null) || wi_inc=
  while IFS= read -r wi_row; do
    [ -n "$wi_row" ] || continue
    wi_k=${wi_row%% *}
    wi_v=${wi_row#* }
    [ "$wi_v" = "$wi_path" ] || [ "$wi_v" = "$wi_file" ] || continue
    wi_d=${wi_k#includeif.gitdir:}
    wi_d=${wi_d%.path}
    case " $wi_list " in *" $wi_d "*) continue ;; esac
    echo "  EXTRA   git includeIf gitdir:$wi_d -> $wi_v; the folder is not in MACHINE_SETUP_WORK_GITDIRS"
    run git config --global --fixed-value --unset-all "$wi_k" "$wi_v"
  done <<EOF
$wi_inc
EOF
  if [ -z "$wi_list" ]; then
    echo "  --      work git identity: MACHINE_SETUP_WORK_GITDIRS not set"
    return 0
  fi
  if [ ! -f "$wi_file" ]; then
    echo "  MISSING $wi_file: copy local-machine-setup/work.gitconfig.example there"
    return 0
  fi
  wi_email=$(git config -f "$wi_file" --get user.email </dev/null) || wi_email=
  wi_name=$(git config -f "$wi_file" --get user.name </dev/null) || wi_name=
  if [ -z "$wi_email" ] || [ -z "$wi_name" ]; then
    echo "  DIFFERS $wi_file sets no user.name or no user.email"
    return 0
  fi
  for wi_dir in $wi_list; do
    # shellcheck disable=SC2088 # a literal ~ in a value, expanded here
    case $wi_dir in
      "~/"*) wi_abs="$HOME/${wi_dir#\~/}" ;;
      /*) wi_abs=$wi_dir ;;
      *) echo "  DIFFERS work git folder $wi_dir is not ~/-relative or absolute"; continue ;;
    esac
    wi_key="includeIf.gitdir:$wi_dir.path"
    wi_have=$(git config --global --get-all "$wi_key" </dev/null) || wi_have=
    if printf '%s\n' "$wi_have" | grep -qxF -e "$wi_path" -e "$wi_file"; then
      wi_on=1
    else
      wi_on=0
      echo "  MISSING git includeIf gitdir:$wi_dir -> $wi_path"
      run_ok git config --global --add "$wi_key" "$wi_path" && [ "$APPLY" -eq 1 ] && wi_on=1
    fi
    wi_n=0
    wi_bad=0
    if ! wi_real=$(cd "$wi_abs" 2>/dev/null && pwd -P) || [ -z "$wi_real" ]; then
      echo "  --      work git folder $wi_dir is not on this machine"
      continue
    fi
    # git decides by the git directory, not by where the files sit, so
    # the stage asks git for each one (sd:13353 review). Candidates: every
    # .git below the folder, inside another checkout too, and each of
    # their linked worktrees, wherever those sit. A package a virtualenv
    # or node_modules vendors is no checkout of the operator's (sd:13475).
    wi_tops=$(find "$wi_abs" \( -name venv -o -name .venv -o -name node_modules \
      -o -name site-packages \) -prune -o -name .git -print -prune 2>/dev/null </dev/null) || :
    # Once each, by physical path: git names a worktree by that path. The
    # spelling below the folder comes first, so it is the one printed.
    wi_repos=$(printf '%s\n' "$wi_tops" | while IFS= read -r wi_repo; do
      [ -n "$wi_repo" ] || continue
      wi_repo=${wi_repo%/.git}
      printf '%s\n' "${wi_repo%/}"
      git -C "$wi_repo" worktree list --porcelain 2>/dev/null </dev/null | sed -n 's/^worktree //p'
    done | while IFS= read -r wi_repo; do
      wi_phys=$(cd "$wi_repo" 2>/dev/null && pwd -P) || continue
      printf '%s\t%s\n' "$wi_phys" "$wi_repo"
    done | awk -F '\t' '!seen[$1]++ {print $2}')
    while IFS= read -r wi_repo; do
      [ -n "$wi_repo" ] && [ -d "$wi_repo" ] || continue
      # The include applies when the git directory is below the folder;
      # --local writes the common directory's config, which a linked
      # worktree shares with its repository.
      wi_gd=$(git -C "$wi_repo" rev-parse --absolute-git-dir 2>/dev/null </dev/null) &&
        wi_gd=$(cd "$wi_gd" 2>/dev/null && pwd -P) &&
        wi_cd=$(cd "$wi_repo" && cd "$(git rev-parse --git-common-dir </dev/null)" 2>/dev/null && pwd -P) || {
        echo "  DIFFERS $wi_repo: git cannot read it as a checkout"
        wi_bad=1
        continue
      }
      case $wi_gd/ in
        "$wi_real"/*) ;;
        *) # Said only for a checkout that sits below the folder.
           case $(cd "$wi_repo" && pwd -P)/ in
             "$wi_real"/*) echo "  --      $wi_repo belongs to a repository outside $wi_dir; git applies no work identity there" ;;
           esac
           continue ;;
      esac
      wi_n=$((wi_n + 1))
      for wi_k in user.email user.name; do
        [ "$wi_k" = user.email ] && wi_want=$wi_email || wi_want=$wi_name
        # The value git would use and the scope it comes from. A worktree
        # value hides a local one, so --apply looks again after each unset.
        for wi_try in 1 2 3; do
          : "$wi_try"
          wi_row=$(git -C "$wi_repo" config --show-scope --get-all "$wi_k" </dev/null | tail -n 1) || wi_row=
          wi_scope=${wi_row%%	*}
          wi_got=${wi_row#*	}
          case $wi_scope in local|worktree) ;; *) break ;; esac
          [ "$wi_got" != "$wi_want" ] || break
          echo "  DIFFERS $wi_repo sets its own $wi_k, which shadows the work identity"
          wi_bad=1
          # The checkout's own identity goes only once the include stands:
          # without it the commit would fall back to the global identity.
          if [ "$APPLY" -eq 1 ] && [ "$wi_on" -eq 0 ]; then
            echo "  SKIP    $wi_repo keeps its $wi_k: the include was not written"
            break
          fi
          case $wi_cd/ in
            "$wi_real"/*) ;;
            *) echo "  SKIP    $wi_repo keeps its $wi_k: its config is outside $wi_dir"
               break ;;
          esac
          run_ok git -C "$wi_repo" config "--$wi_scope" --unset-all "$wi_k" && [ "$APPLY" -eq 1 ] || break
        done
        # Past the checkout's own values: with the include in place, what
        # is left must be the work identity (a later [user] block is not).
        case $wi_scope in local|worktree) continue ;; esac
        if [ "$wi_on" -eq 1 ] && [ "$wi_got" != "$wi_want" ]; then
          echo "  DIFFERS $wi_repo commits with $wi_k '$wi_got', not the work identity"
          wi_bad=1
        fi
      done
    done <<EOF
$wi_repos
EOF
    [ "$wi_bad" -eq 1 ] || echo "  ok      work git identity for $wi_n checkouts in $wi_dir"
  done
}

# This checkout as an sd plugin (sd:7352): local-cswap's sync reads
# sys.cswap_account through `sd config get`, which refuses a prefix no plugin
# registered. Registration lives in each machine's own config, hub and
# satellite alike, so this stage, which every profile runs, adds it. The main
# checkout, as leak_guards names it: a worktree's path dies with the worktree.
# sd stores the resolved path, so a row naming it resolved is ours too. A row
# for the prefix from another root is reported, never replaced: sd has no
# remove verb, and the operator picks the checkout. A failed list is SKIP,
# never MISSING. The research plugin, at the pack's sibling sd-plugins
# checkout, registers the same way (sd:15434): its manifest bin links
# sd-research-kit; a machine without that checkout skips it. The skills
# plugin beside it is the same (sd:16850): the pack finds `sd skill` (all but
# `scan`) and `sd skill-adopt` only through it.
sys_plugin() {
  . "$ROOT/lib/config.sh"
  if sp_main=$(st_main_checkout "$ROOT"); then
    plugin_ensure sys "$sp_main"
  else
    echo "  SKIP    sys sd plugin: git cannot name the main checkout of $ROOT"
  fi
  plugin_ensure research "$(dirname "$SD_PACK_ROOT")/sd-plugins/research"
  plugin_ensure skills "$(dirname "$SD_PACK_ROOT")/sd-plugins/skills"
}

# Registers the plugin at <dir> unless `sd plugin list` has it. <label>
# names it until its manifest's prefix is read.
plugin_ensure() { # label dir
  sp_main=$2
  sp_prefix=$(sed -n 's/^ *"prefix": *"\([a-z0-9-]*\)".*/\1/p' "$sp_main/sd-plugin.json" 2>/dev/null | head -1)
  if [ -z "$sp_prefix" ]; then
    echo "  SKIP    $1 sd plugin: $sp_main has no sd-plugin.json with a prefix"
    return 0
  fi
  sp_sd="$SD_PACK_ROOT/bin/sd"
  if [ ! -x "$sp_sd" ]; then
    echo "  SKIP    $sp_prefix sd plugin: no $sp_sd; the next run adds it once the pack is here"
    return 0
  fi
  sp_rc=0
  sp_rows=$(bound_step 60 "$sp_sd" plugin list 2>/dev/null) || sp_rc=$?
  if [ "$sp_rc" -ne 0 ]; then
    echo "  SKIP    $sp_prefix sd plugin: sd plugin list failed (exit $sp_rc); the next run asks again"
    return 0
  fi
  sp_real=$(cd "$sp_main" && pwd -P)
  sp_found=
  sp_other=
  # `<prefix>  <root>[  <detail>]`; `?` is an unreadable root's prefix.
  while IFS= read -r sp_row; do
    case $sp_row in *"  "*) ;; *) continue ;; esac
    sp_have=${sp_row%%  *}
    sp_root=${sp_row#*  }
    sp_root=${sp_root%%  *}
    if [ "$sp_root" = "$sp_main" ] || [ "$sp_root" = "$sp_real" ]; then
      sp_found=$sp_have
    elif [ "$sp_have" = "$sp_prefix" ]; then
      # Resolved for this prefix's rows alone: another root may sit on a
      # share that does not answer.
      if [ "$(cd "$sp_root" 2>/dev/null && pwd -P)" = "$sp_real" ]; then
        sp_found=$sp_have
      else
        sp_other=$sp_root
      fi
    fi
  done <<EOF
$sp_rows
EOF
  if [ "$sp_found" = "$sp_prefix" ]; then
    echo "  ok      $sp_prefix sd plugin from $sp_main"
  elif [ -n "$sp_found" ]; then
    echo "  DIFFERS $sp_prefix sd plugin: sd plugin list reads $sp_main as '$sp_found'; run \`sd plugin list\` to see why"
  elif [ -n "$sp_other" ]; then
    echo "  DIFFERS $sp_prefix sd plugin is registered from $sp_other, not $sp_main; remove that root from \`plugins\` in the pack's config.json, then rerun"
  else
    echo "  MISSING $sp_prefix sd plugin: $sp_main is not registered"
    run bound_step 60 "$sp_sd" plugin add "$sp_main"
  fi
}

# Whether GitHub serves a repository's refs to anyone: `public`, `private`,
# `offline` or `unknown <code>`. One unauthenticated request for the refs a
# clone reads first: -q skips ~/.curlrc and nothing sends a credential, so a
# private repository answers 401 (404 when gone). Any other answer is unknown,
# never private: a 403 is GitHub limiting the rate, not a verdict. `offline`
# is no connection at all, so the caller stops asking.
repo_visibility() { # owner/repo
  code=$(curl -q -s -L -o /dev/null -w '%{http_code}' --connect-timeout 3 --max-time 5 \
    "https://github.com/$1.git/info/refs?service=git-upload-pack" </dev/null) || :
  case $code in
    200) echo public ;;
    401|404) echo private ;;
    ''|000) echo offline ;;
    *) echo "unknown $code" ;;
  esac
}

# owner/repo for a remote on GitHub; nothing, and exit 1, for any other.
github_slug() { # remote url
  case $1 in
    git@github.com:*) s=${1#git@github.com:} ;;
    ssh://git@github.com/*) s=${1#ssh://git@github.com/} ;;
    https://github.com/*) s=${1#https://github.com/} ;;
    *) return 1 ;;
  esac
  s=${s%/}
  s=${s%.git}
  case $s in
    */*/*|/*|*/) return 1 ;;
    ?*/?*) printf '%s\n' "$s" ;;
    *) return 1 ;;
  esac
}

# lg_shape <file>: whether <file> has the shape leak-guard.sh install
# writes, for any guard path and verb: guard_wrote there, which decides
# what install replaces (sd:12929). An older shape heals as STALE.
lg_shape() {
  LC_ALL=C awk '
    NR == 1 && $0 != "#!/bin/sh" { bad = 1 }
    NR == 2 && $0 != "# installed by local-leak-guard" { bad = 1 }
    NR == 3 && $0 !~ /^exec sh \047[^\047]*\/local-leak-guard\/leak-guard\.sh\047 (hook|commit-hook) "\$@"$/ { bad = 1 }
    END { exit (bad || NR != 3) }' "$1" </dev/null
}

# local-leak-guard's pre-push and commit-msg hooks in each public managed
# repo checked out here (sd:3384, sd:12843); a private one stays without them. Only the exact hook
# `leak-guard.sh install` writes, executable, is ok: text
# that names the guard does not prove it runs (review round 1). A hook with
# leak-guard's MARKER that differs is STALE and rewritten whatever the
# visibility. A hook another tool wrote is never replaced: in a public repo
# it is DIFFERS for the operator to review. Only a repo without the guard asks
# GitHub, so status touches the network for those alone; a failed list or
# probe is SKIP, never "private".
leak_guards() {
  if [ ! -f "$ROOT/local-leak-guard/leak-guard.sh" ]; then
    echo "  SKIP    leak guard hooks: local-leak-guard missing from the repo"
    return 0
  fi
  # The main checkout's guard, as cmd_install resolves it: a linked worktree's
  # path fails every push once the worktree is removed (sd:3390).
  . "$ROOT/lib/config.sh"
  if ! main=$(st_main_checkout "$ROOT"); then
    echo "  SKIP    leak guard hooks: git cannot name the main checkout of $ROOT"
    return 0
  fi
  guard="$main/local-leak-guard/leak-guard.sh"
  if [ ! -f "$guard" ]; then
    echo "  SKIP    leak guard hooks: $guard is missing from the main checkout"
    return 0
  fi
  if ! rows=$("$SD_PACK_ROOT/bin/sd" db repo list --managed 2>/dev/null </dev/null); then
    echo "  SKIP    leak guard hooks: sd db repo list --managed failed"
    return 0
  fi
  offline=0
  # commit-msg runs the guard's commit-hook verb; a main checkout older than
  # that verb would refuse every commit, so expect pre-push alone (round 1).
  pairs=pre-push:hook
  if sh "$guard" help 2>/dev/null </dev/null | grep -qF 'leak-guard.sh commit-hook MSGFILE'; then
    pairs="$pairs commit-msg:commit-hook"
  fi
  # `sd-db: <path>  <remote>  ...`: two spaces between fields, and a path may
  # hold one.
  printf '%s\n' "$rows" | sed -n 's/^sd-db: //p' |
  while IFS= read -r row; do
    repo=${row%%  *}
    url=${row#*  }
    url=${url%%  *}
    # shellcheck disable=SC2088 # a literal ~ in a value, expanded here
    case $repo in
      "~/"*) dir="$HOME/${repo#\~/}" ;;
      *) dir=$repo ;;
    esac
    [ -e "$dir/.git" ] || continue
    if ! hooks=$(git -C "$dir" rev-parse --git-path hooks 2>/dev/null </dev/null); then
      echo "  SKIP    $repo leak guard: git cannot name its hooks folder"
      continue
    fi
    case $hooks in /*) ;; *) hooks="$dir/$hooks" ;; esac
    # git reads a relative core.hooksPath from each worktree's root, so
    # hook files there miss linked worktrees; install registers git's
    # config hooks instead (sd:12871).
    relative=0
    hp=$(git -C "$dir" config --get core.hooksPath 2>/dev/null </dev/null) || hp=""
    case $hp in
      "" | /* | "~"*) ;;
      *) relative=1 ;;
    esac
    # Each hook as cmd_install in leak-guard.sh writes it (hook_text),
    # MARKER and all; test_leak_guard_hooks installs through it, so a change
    # there fails here. pre-push checks a push, commit-msg a commit, in
    # every worktree of the repo (sd:12843).
    exact=0
    mine=0
    foreign=""
    edited=""
    todo=""
    want=0
    for pair in $pairs; do
      want=$((want + 1))
      name=${pair%%:*}
      hook="$hooks/$name"
      if [ "$relative" -eq 1 ]; then
        # config_hook in leak-guard.sh: git's config hook leak-guard-<name>.
        cmd=$(git -C "$dir" config --get "hook.leak-guard-$name.command" 2>/dev/null </dev/null) || cmd=""
        event=$(git -C "$dir" config --get "hook.leak-guard-$name.event" 2>/dev/null </dev/null) || event=""
        # A guard file in any worktree's folder still runs beside it;
        # install retires it (retire_hook_files).
        old=$(git -C "$dir" worktree list --porcelain 2>/dev/null </dev/null | sed -n 's/^worktree //p' |
          while IFS= read -r wt; do
            # A link is another tool's, whatever it points at (round 2).
            [ ! -L "$wt/$hp/$name" ] || continue
            grep -lF "# installed by local-leak-guard" "$wt/$hp/$name" 2>/dev/null </dev/null || :
          done)
        if [ "$event" = "$name" ] && [ "$cmd" = "sh '$guard' ${pair#*:}" ]; then
          if [ -z "$old" ]; then
            exact=$((exact + 1))
          else
            mine=1
            todo="$todo DOUBLE:$name"
          fi
        elif [ -n "$cmd$event" ] || { [ -f "$hook" ] && [ ! -L "$hook" ] && grep -qF "# installed by local-leak-guard" "$hook"; }; then
          mine=1
          todo="$todo RELATIVE:$name"
        else
          todo="$todo MISSING:$name"
        fi
        continue
      fi
      # Another tool's commit-msg hook stays where its installer looks
      # (the pack's `make hooks` refuses any other file there); the guard
      # runs beside it as git's config hook (sd:12935).
      if [ "$name" = commit-msg ] && { [ -L "$hook" ] ||
        { [ -e "$hook" ] && ! grep -qF "# installed by local-leak-guard" "$hook"; }; }; then
        cmd=$(git -C "$dir" config --get "hook.leak-guard-$name.command" 2>/dev/null </dev/null) || cmd=""
        event=$(git -C "$dir" config --get "hook.leak-guard-$name.event" 2>/dev/null </dev/null) || event=""
        if [ "$event" = "$name" ] && [ "$cmd" = "sh '$guard' ${pair#*:}" ]; then
          exact=$((exact + 1))
        elif [ -n "$cmd$event" ]; then
          mine=1
          todo="$todo BESIDE:$name"
        else
          todo="$todo MISSING:$name"
        fi
        continue
      fi
      # A link at the hook path is another tool's, even one to a file
      # the guard wrote for another clone: install writes a file, and
      # writing through a link changes what other clones run (round 2).
      if [ -f "$hook" ] && [ ! -L "$hook" ] && [ -x "$hook" ] &&
        printf '#!/bin/sh\n# installed by local-leak-guard\nexec sh '\''%s'\'' %s "$@"\n' "$guard" "${pair#*:}" |
          cmp -s - "$hook"; then
        # A config hook left from a relative path runs beside the file;
        # install removes it.
        if git -C "$dir" config --get-regexp "^hook[.]leak-guard-${name}[.]" >/dev/null 2>&1 </dev/null; then
          mine=1
          todo="$todo DOUBLE:$name"
        else
          exact=$((exact + 1))
        fi
      elif [ -f "$hook" ] && [ ! -L "$hook" ] && lg_shape "$hook"; then
        mine=1
        todo="$todo STALE:$name"
      elif [ -f "$hook" ] && [ ! -L "$hook" ] && grep -qF "# installed by local-leak-guard" "$hook"; then
        # The guard's file with lines someone changed: install keeps it
        # (sd:12929), so it is the operator's to review.
        mine=1
        edited="$edited $pair"
      elif [ -e "$hook" ] || [ -L "$hook" ]; then
        foreign="$foreign $pair"
      else
        todo="$todo MISSING:$name"
      fi
    done
    if [ "$exact" -eq "$want" ]; then
      echo "  ok      $repo leak guard"
      continue
    fi
    # A repo holding any of the guard's hooks is guarded already: finish it
    # whatever the visibility, as a STALE hook always was.
    if [ "$exact" -eq 0 ] && [ "$mine" -eq 0 ]; then
      if ! slug=$(github_slug "$url"); then
        echo "  SKIP    $repo leak guard: its remote is not on GitHub, so its visibility is unknown"
        continue
      fi
      if [ "$offline" -eq 1 ]; then
        echo "  SKIP    $repo leak guard: GitHub did not answer; the next run asks again"
        continue
      fi
      visibility=$(repo_visibility "$slug")
      case $visibility in
        private) continue ;;
        offline)
          offline=1
          echo "  SKIP    $repo leak guard: GitHub did not answer; the next run asks again"
          continue
          ;;
        unknown*)
          echo "  SKIP    $repo leak guard: GitHub answered ${visibility#unknown }; the next run asks again"
          continue
          ;;
      esac
    fi
    # Another tool's hook is the operator's to review; the other hook still
    # installs, so one never leaves the other unguarded (round 1).
    for pair in $foreign; do
      echo "  DIFFERS $repo has a ${pair%%:*} hook local-leak-guard did not write; review it, then merge it with \`sh '$guard' ${pair#*:} \"\$@\"\` or remove it"
    done
    for pair in $edited; do
      echo "  DIFFERS $repo has a ${pair%%:*} hook local-leak-guard wrote and someone edited; review it, then restore it with \`sh '$guard' ${pair#*:} \"\$@\"\` or remove it"
    done
    [ -n "$todo" ] || continue
    names=""
    for item in $todo; do
      names="$names ${item#*:}"
      case $item in
        STALE:*) echo "  STALE   $repo leak guard ${item#STALE:} hook: not the executable hook leak-guard.sh install writes" ;;
        DOUBLE:*) echo "  STALE   $repo leak guard ${item#DOUBLE:} hook: the guard runs both as a hook file and as git's config hook" ;;
        RELATIVE:*) echo "  STALE   $repo leak guard ${item#RELATIVE:} hook: core.hooksPath is relative, and git's config hook for it is not the guard's" ;;
        BESIDE:*) echo "  STALE   $repo leak guard ${item#BESIDE:} hook: git's config hook beside another tool's hook is not the guard's" ;;
        *) echo "  MISSING $repo leak guard ${item#MISSING:} hook" ;;
      esac
    done
    # This checkout's installer, the one this stage's checks match: the
    # main checkout's may predate `install REPO HOOK...` and stop at
    # another tool's hook (round 2). It names the main guard in the hook.
    # shellcheck disable=SC2086 # hook names, no spaces
    try_run sh "$ROOT/local-leak-guard/leak-guard.sh" install "$dir" $names ||
      echo "  FAILED  $repo leak guard: leak-guard.sh install did not finish"
  done
}

# The shared CLAUDE.local.md keys, SHARED_LOCAL_KEYS in claude_settings.py, in
# each auto repo checked out here (sd:3030). The source wins for those keys;
# the repo's other keys, its comments and the lines outside the block stay.
# A file git does not ignore is reported and never written: the block is
# per machine, and a tracked copy would publish it.
# The config root is a clone of the operator's private config repository
# (sd:9091); MACHINE_SETUP_CONFIG_REMOTE names it. --apply joins a root that
# is no clone yet: every file on disk stays as it is, a file only the remote
# holds is written, and what differs then shows as uncommitted. A fresh
# machine clones it by hand first: the profiles this script reads live there.
# Uncommitted or unpushed config is DIFFERS, an attention line in status, so
# an edit lands in git; a commit of cron_copy_commit's own is none (sd:16025).
# repo-sync never lists the clone: it is no ~/repos path.
# --apply also pulls a clean root on main that is only behind origin/main.
# cc_copy ROOT PATH: PATH holds origin/main's bytes and exec bit, so
# staging it gives the index origin/main's entry and the fast-forward
# writes nothing there. The pull stages such a file, which leaves it in
# place: no rewrite, so its mode, owner, xattrs and ACLs stay (sd:10014,
# sd:11815). Any failed probe means no copy.
cc_copy() {
  cc_f=$1/$2
  [ -f "$cc_f" ] && [ ! -L "$cc_f" ] || return 1
  cc_entry=$(GIT_LITERAL_PATHSPECS=1 git -C "$1" ls-tree --format='%(objectmode) %(objectname)' origin/main -- "$2" 2>/dev/null) || return 1
  # git records the owner's exec bit alone.
  cc_x=$(ls -ld "$cc_f" 2>/dev/null | cut -c4) || return 1
  case $cc_entry in
    "100644 "*) [ "$cc_x" = - ] || return 1 ;;
    "100755 "*) [ "$cc_x" = x ] || return 1 ;;
    *) return 1 ;;
  esac
  cc_blob=$(git -C "$1" hash-object --no-filters -- "$2" 2>/dev/null) || return 1
  [ "$cc_blob" = "${cc_entry#* }" ]
}

# cc_scan: read the root's git status into cc_n (dirty entries),
# cc_untracked (untracked paths) and, while cc_tip_ok is set,
# cc_copy_paths and cc_copies: entries cc_copy approves. Only the index
# side decides what the pull may write there: an untracked (??) or
# unstaged (" M") copy goes in cc_stage_paths, to stage and unstage; a
# staged one whose worktree matches its index ("A ", "M ") needs no
# staging, so its index stays as the operator left it. Any other entry
# (an index edit the worktree does not hold, a rename, a conflict, a
# name git quotes) is no copy, so the pull never writes an index-only
# edit (review round 5).
cc_scan() {
  cc_dirty=$(git -c core.quotepath=off -C "$cc_root" status --porcelain -uall 2>/dev/null) || return 1
  cc_n=$(printf '%s' "$cc_dirty" | grep -c . || :)
  cc_untracked=$(printf '%s\n' "$cc_dirty" | sed -n 's/^?? //p')
  cc_copy_paths=
  cc_stage_paths=
  cc_copies=0
  [ -n "$cc_tip_ok" ] || return 0
  while IFS= read -r cc_l; do
    case $cc_l in ???\"*) continue ;; '?? '* | ' M '* | 'A  '* | 'M  '*) ;; *) continue ;; esac
    cc_p=${cc_l#???}
    cc_copy "$cc_root" "$cc_p" || continue
    cc_copy_paths="$cc_copy_paths$cc_p
"
    case $cc_l in '?? '* | ' M '*) cc_stage_paths="$cc_stage_paths$cc_p
" ;; esac
    cc_copies=$((cc_copies + 1))
  done <<CC_EOF
$cc_dirty
CC_EOF
}

# cc_stage_copies: stage each of cc_stage_paths; cc_unstage_copies takes
# them back out. After a fast-forward the index already matches HEAD
# there, so the reset changes nothing; after a failed one the files are
# as before. An interrupted run leaves a staged copy ("A "), which the
# next scan takes as a copy that needs no staging.
cc_stage_copies() {
  printf '%s' "$cc_stage_paths" | while IFS= read -r csc_p; do
    GIT_LITERAL_PATHSPECS=1 git -C "$cc_root" add -- "$csc_p" </dev/null >/dev/null 2>&1 || exit 1
  done
}
cc_unstage_copies() {
  printf '%s' "$cc_stage_paths" | while IFS= read -r cuc_p; do
    GIT_LITERAL_PATHSPECS=1 git -C "$cc_root" reset -q -- "$cuc_p" </dev/null >/dev/null 2>&1 || :
  done
}

# cc_is_seed REL: an untracked cron-jobs/jobs/<job>.job that is byte for
# byte its repository example, as the cron stage seeds it, and that
# origin/main does not hold. Such a file is no config of the operator's
# to commit, and no pull writes its path (sd:11815). Any failed probe
# means no seed, so the file counts as uncommitted.
cc_is_seed() {
  cc_example_bytes "$1" || return 1
  cis_entry=$(GIT_LITERAL_PATHSPECS=1 git -C "$cc_root" ls-tree origin/main -- "$1" 2>/dev/null) || return 1
  [ -z "$cis_entry" ]
}

# cc_example_bytes REL: REL is a regular cron-jobs/jobs/<job>.job that
# holds its example's bytes, as the cron stage seeds it, now or as an
# older version had them (cron_copy_from_example).
cc_example_bytes() {
  case $1 in cron-jobs/jobs/*/* | \"*) return 1 ;; cron-jobs/jobs/?*.job) ;; *) return 1 ;; esac
  [ -f "$cc_root/$1" ] && [ ! -L "$cc_root/$1" ] || return 1
  cmp -s "$ROOT/local-cron-jobs/examples/${1#cron-jobs/jobs/}" "$cc_root/$1" \
    || cron_copy_from_example "$cc_root/$1" "$(basename "$1" .job)"
}

# cc_ahead_is_ours: a job here made each change of each unpushed commit, so
# nothing of the operator's waits for a push. Two kinds count:
# - one version of an example job replaced by another, as cron_copy_commit
#   does (sd:16025); the examples hold those lines. A job added, moved,
#   removed or given another mode is the operator's choice of where it
#   runs, whatever bytes it holds.
# - a roster of this profile written or added by a commit with
#   profile_commit.py's MESSAGE: the next capture writes it again (sd:16050).
cc_ahead_is_ours() {
  # A commit is `= <subject>`, then one line a change:
  # `:100644 100644 <old blob> <new blob> M<TAB><path>`.
  cao_log=$(git -c core.quotepath=off -C "$cc_root" log -m --raw --no-renames --no-abbrev \
    --format='= %s' '@{u}..HEAD' 2>/dev/null) || return 1
  printf '%s\n' "$cao_log" | grep -q '^:' || return 1
  cao_blob=$(mktemp) || return 1
  cao_rc=0
  cao_subject=
  while read -r cao_was cao_rest; do
    case $cao_was in '') continue ;; =) cao_subject=$cao_rest; continue ;; esac
    read -r cao_mode cao_old cao_new cao_kind cao_path <<CAO_CHANGE
$cao_rest
CAO_CHANGE
    case "$cao_was $cao_mode $cao_kind $cao_path" in
      */profiles/*/*) ;;
      ":100644 100644 M machine-setup/profiles/$PROFILE."?* | ":000000 100644 A machine-setup/profiles/$PROFILE."?*)
        [ "$cao_subject" != "profile-autocapture: record additive roster changes" ] || continue ;;
    esac
    case $cao_path in cron-jobs/jobs/?*.job) ;; *) cao_rc=1 ;; esac
    [ "$cao_kind$cao_was" = "M:$cao_mode" ] || cao_rc=1
    for cao_id in "$cao_old" "$cao_new"; do
      [ "$cao_rc" = 0 ] || break 2
      { git -C "$cc_root" cat-file blob "$cao_id" > "$cao_blob" 2>/dev/null &&
        cron_copy_from_example "$cao_blob" "$(basename "$cao_path" .job)"; } || cao_rc=1
    done
  done <<CAO_EOF
$cao_log
CAO_EOF
  rm -f "$cao_blob"
  return "$cao_rc"
}

# cc_is_held REL: an untracked seed (cc_example_bytes) whose path
# origin/main holds with other bytes and the same exec bit: another
# machine published the job file. Untracked, it stopped every pull
# (sd:12078). It is no config of the operator's, so --apply gives it
# origin/main's bytes (cc_fill_held), keeping its mode, xattrs and
# ACLs; it is then a copy the pull stages past.
cc_is_held() {
  cc_example_bytes "$1" || return 1
  cih_entry=$(GIT_LITERAL_PATHSPECS=1 git -C "$cc_root" ls-tree --format='%(objectmode) %(objectname)' origin/main -- "$1" 2>/dev/null) || return 1
  cih_x=$(ls -ld "$cc_root/$1" 2>/dev/null | cut -c4) || return 1
  case $cih_entry in
    "100644 "*) [ "$cih_x" = - ] || return 1 ;;
    "100755 "*) [ "$cih_x" = x ] || return 1 ;;
    *) return 1 ;;
  esac
  cih_blob=$(git -C "$cc_root" hash-object --no-filters -- "$1" 2>/dev/null) || return 1
  [ "$cih_blob" != "${cih_entry#* }" ]
}

# cc_held_list: cc_untracked's held seeds now, one per line. None while
# cc_tip_ok is unset, as for copies: a cached origin/main that is not
# the remote's tip may promise bytes the remote dropped (review round 3).
cc_held_list() {
  [ -n "$cc_tip_ok" ] || return 0
  while IFS= read -r chl_p; do
    [ -z "$chl_p" ] || ! cc_is_held "$chl_p" || printf '%s\n' "$chl_p"
  done <<CHL_EOF
$cc_untracked
CHL_EOF
}

# cc_fill_held: give each of cc_held_paths origin/main's bytes. The new
# file is a cp -p clone in the git folder (mode, owner, xattrs and ACLs
# kept), a place that holds no file of the operator's: beside the job
# file, a scratch name could be theirs (review round 3). It is filled,
# synced to disk and put in place by rename(2) alone: mv copies across
# filesystems, and an unsynced rename can surface empty after a power
# loss (review round 2). Cron reads the old file or the new one, never
# a partial one. A failed step, a git folder on another filesystem too,
# leaves the job file as it was; an interrupted run leaves at most the
# scratch file, which the next fill overwrites.
cc_fill_held() {
  cfh_new=$(git -C "$cc_root" rev-parse --absolute-git-dir 2>/dev/null)/cc-held.new || return 1
  printf '%s\n' "$cc_held_paths" | while IFS= read -r cfh_p; do
    [ -n "$cfh_p" ] || continue
    rm -f "$cfh_new"
    cp -p "$cc_root/$cfh_p" "$cfh_new" \
      && python3 -c 'import os, subprocess, sys
root, rel, new = sys.argv[1:]
dst = os.path.join(root, rel)
data = subprocess.run(["git", "-C", root, "cat-file", "blob", "origin/main:" + rel],
                      check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE).stdout
with open(new, "r+b") as f:
    f.write(data)
    f.truncate()
    f.flush()
    os.fsync(f.fileno())
os.replace(new, dst)
d = os.open(os.path.dirname(dst), os.O_RDONLY)
try:
    os.fsync(d)
finally:
    os.close(d)' "$cc_root" "$cfh_p" "$cfh_new" </dev/null 2>/dev/null \
      || { rm -f "$cfh_new"; exit 1; }
  done
}

# cc_seed_count: how many of cc_untracked's files are seeds now.
cc_seed_count() {
  csc_n=0
  while IFS= read -r csc_p; do
    [ -z "$csc_p" ] || ! cc_is_seed "$csc_p" || csc_n=$((csc_n + 1))
  done <<CSC_EOF
$cc_untracked
CSC_EOF
  printf '%s\n' "$csc_n"
}

# cc_origin VERB...: a git call to the config root's origin, bounded. After
# a reboot the ssh agent holds no key, and that one fetch failed every full
# update (sd:14333), so a failed call to GitHub over ssh runs once more over
# https, as repo-sync's does. The rewrite ends with its subshell. Returns
# the last call's code.
cc_origin() {
  cco_rc=0
  bound_step 120 git -C "$cc_root" "$@" || cco_rc=$?
  [ "$cco_rc" -ne 0 ] && [ "${REPO_SYNC_HTTPS:-}" != 1 ] || return "$cco_rc"
  case $(git -C "$cc_root" config --get remote.origin.url) in
    git@github.com:* | ssh://git@github.com/*) ;;
    *) return "$cco_rc" ;;
  esac
  echo "  --      config root $cc_root: git $1 over ssh failed (exit $cco_rc); trying https" >&2
  (. "$ROOT/lib/github_https.sh"; st_github_https; bound_step 120 git -C "$cc_root" "$@")
}

# cc_fetch: fetch origin; one that fails over https too is one failure. Only
# an --apply run calls it. cc_fetched holds the last one's code.
cc_fetch() {
  ccf_rc=0
  cc_origin fetch -q origin || ccf_rc=$?
  cc_fetched=$ccf_rc
  [ "$ccf_rc" -eq 0 ] || note_failure "git -C $cc_root fetch -q origin" "$ccf_rc"
  return "$ccf_rc"
}

config_clone() {
  cc_root=$SYSTEM_TOOLS_CONFIG
  cc_remote=${MACHINE_SETUP_CONFIG_REMOTE:-}
  cc_fetched=
  if [ ! -e "$cc_root/.git" ]; then
    [ -n "$cc_remote" ] || return 0
    if [ "$APPLY" -ne 1 ]; then
      echo "  MISSING config root $cc_root is no clone of $cc_remote; update repos --apply joins it"
      return 0
    fi
    # After the mixed reset, ls-files -d lists the files the root lacks.
    if run_ok git -C "$cc_root" init -q -b main \
       && run_ok git -C "$cc_root" remote add origin "$cc_remote" \
       && cc_fetch \
       && run_ok git -C "$cc_root" reset -q origin/main \
       && run_ok git -C "$cc_root" branch -q -u origin/main \
       && run_ok sh -c 'git -C "$1" ls-files -d -z | xargs -0 git -C "$1" checkout-index -q --' sh "$cc_root"; then
      echo "  JOINED  config root $cc_root to $cc_remote"
    else
      # A half join would read as a clone with everything uncommitted.
      rm -rf "$cc_root/.git"
      return 0
    fi
  fi
  # -uall lists each untracked file, so a copy inside a new folder counts.
  cc_tip_ok=
  if ! cc_scan; then
    echo "  FAILED  git status in config root $cc_root"
    return 0
  fi
  # A file with origin/main's bytes and exec bit (cc_copy) is no change
  # to commit: STALE, not DIFFERS, and --apply pulls past it by staging
  # it, so it stays in place (sd:10014, sd:11815). A copy is named only
  # while the cached origin/main is the remote's tip; --apply fetches
  # first.
  if [ "$cc_n" -gt 0 ]; then
    [ "$APPLY" -ne 1 ] || cc_fetch || :
    cc_tip=$(cc_origin ls-remote origin refs/heads/main 2>/dev/null) || cc_tip=
    cc_tip=$(printf '%s' "$cc_tip" | cut -f1)
    [ -n "$cc_tip" ] && [ "$cc_tip" = "$(git -C "$cc_root" rev-parse -q --verify origin/main 2>/dev/null)" ] && cc_tip_ok=1
    cc_scan || :
  fi
  cc_ahead=$(git -C "$cc_root" rev-list --count '@{u}..HEAD' 2>/dev/null) || cc_ahead=0
  # A seeded job file is not uncommitted config (sd:11815): it is not
  # DIFFERS and blocks no pull. Nothing publishes, moves or removes it:
  # a pushed seed met untracked copies on other machines, and a removal
  # loses a mode, an xattr or an ACL (review rounds 2 and 3). A seed
  # whose path origin/main now holds changed is held (cc_is_held): --apply
  # writes origin/main's bytes into it so the pull goes on (sd:12078).
  cc_seeds=$(cc_seed_count)
  cc_held_paths=$(cc_held_list)
  cc_held=$(printf '%s\n' "$cc_held_paths" | grep -c . || :)
  # --apply fast-forwards a root on main that is only behind (sd:9125)
  # and holds nothing but copies and seeds; anything else stays as it
  # is. Pushing stays by hand: the scan comes first. After the pull's own
  # fetch the copies and seeds are counted again: a change ends the pull.
  if [ "$APPLY" -eq 1 ] && [ "$((cc_n - cc_copies - cc_seeds - cc_held))$cc_ahead" = 00 ]; then
    cc_branch=$(git -C "$cc_root" symbolic-ref -q --short HEAD) || cc_branch=
    cc_was=$cc_copies
    if [ "$cc_branch" != main ]; then
      echo "  SKIP    config root $cc_root is on ${cc_branch:-a detached HEAD}, not main; no pull"
    elif cc_fetch \
         && [ "$(git -C "$cc_root" rev-list --count HEAD..origin/main)" -gt 0 ] \
         && cc_tip_ok=1 && cc_scan && [ "$cc_copies" -eq "$cc_was" ] \
         && [ "$(cc_seed_count)" -eq "$cc_seeds" ] \
         && [ "$(cc_held_list)" = "$cc_held_paths" ] \
         && [ "$((cc_n - cc_copies - cc_seeds - cc_held))" -eq 0 ] \
         && cc_fill_held && cc_scan \
         && [ "$cc_copies" -eq "$((cc_was + cc_held))" ]; then
      if cc_stage_copies && run_ok git -C "$cc_root" merge -q --ff-only origin/main; then
        echo "  PULLED  config root $cc_root to $(git -C "$cc_root" rev-parse --short HEAD)"
      fi
      cc_unstage_copies
    fi
    if ! cc_scan; then
      echo "  FAILED  git status in config root $cc_root"
      return 0
    fi
    cc_seeds=$(cc_seed_count)
    cc_held_paths=$(cc_held_list)
    cc_held=$(printf '%s\n' "$cc_held_paths" | grep -c . || :)
  fi
  printf '%s' "$cc_copy_paths" | while IFS= read -r cc_p; do
    echo "  STALE   config root $cc_root/$cc_p is identical to origin/main's; --apply pulls past it once nothing else is uncommitted"
  done
  printf '%s\n' "$cc_held_paths" | while IFS= read -r cc_p; do
    [ -n "$cc_p" ] || continue
    echo "  STALE   config root $cc_root/$cc_p is a seeded job file origin/main holds changed; --apply takes origin/main's once nothing else is uncommitted"
  done
  cc_open=$((cc_n - cc_copies - cc_seeds - cc_held))
  [ "$cc_open" -le 0 ] || echo "  DIFFERS config root $cc_root has $cc_open uncommitted change(s); commit them there"
  if [ "$cc_ahead" -gt 0 ]; then
    # Behind as well, the root takes no pull until someone pushes.
    cc_quiet=
    if cc_ahead_is_ours; then
      [ "$APPLY" -ne 1 ] || cc_fetch || :
      [ "$(git -C "$cc_root" rev-list --count 'HEAD..@{u}' 2>/dev/null)" != 0 ] || cc_quiet=1
    fi
    if [ -n "$cc_quiet" ]; then
      echo "  --      config root $cc_root has $cc_ahead unpushed commit(s) of replaced job copies or captured rosters alone; they go with your next push"
    else
      echo "  DIFFERS config root $cc_root has $cc_ahead unpushed commit(s); push them"
    fi
  fi
  if [ "$((cc_n - cc_seeds))$cc_ahead" = 00 ]; then
    if [ "$cc_seeds" -eq 0 ]; then
      echo "  ok      config root $cc_root committed"
    else
      echo "  ok      config root $cc_root committed ($cc_seeds seeded job file(s) untracked)"
    fi
  fi
  # Config origin/main holds and this root does not never reached this
  # machine; no line above says so (sd:16843). repo-sync's refresh_answer
  # reads this one. A failed fetch is its own FAILED line.
  if [ "$APPLY" -eq 1 ]; then
    [ -n "$cc_fetched" ] || cc_fetch || :
    cc_behind=$(git -C "$cc_root" rev-list --count HEAD..origin/main 2>/dev/null) || cc_behind="an unknown number of"
    [ "$cc_fetched" != 0 ] || [ "$cc_behind" = 0 ] \
      || echo "  DIFFERS config root $cc_root is $cc_behind commit(s) behind origin/main; this run did not pull them"
  fi
}
