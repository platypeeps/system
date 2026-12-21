# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the shell stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# Converge the login shell from macOS's default zsh to Homebrew bash. The
# repo's interactive tooling is bash-first (local-cswap, cron-jobs' `local`),
# and /bin/bash is the frozen 3.2 from 2007, so the shell worth converging to
# is brew's. Runs as part of setup and stands alone afterwards:
# `machine-setup.sh update shell --apply`.
#
# Ordered directly after stage_brew on purpose — it needs brew — but does not
# assume brew succeeded: a fresh macOS has no Homebrew at all, so this stage
# ensures it (PATH first, then the official installer) rather than telling the
# user to come back later. Paths come from `brew --prefix` — /opt/homebrew on
# Apple Silicon, /usr/local on Intel; hardcoding one already burned doctor's
# login-shell check once (see cmd_doctor).
#
# Switching the login shell does NOT orphan the credential layer: brew bash
# reads ~/.bash_profile, which sources ~/.config/shell/env.sh, same as
# ~/.zshenv does for zsh. The stage verifies that loader line instead of
# assuming it, since ~/.bash_profile is machine-local (never captured).

# The file with each command that sources env.sh guarded, so a headless
# builder's shell does not regain the credentials its dispatcher left out
# (sd:15150). The guard wraps the command, not the line, so it holds inside
# an `if` and after `&&` or `||`. A command with an argument is no match.
builder_guarded() { # file
  # shellcheck disable=SC2016 # the login shell expands it
  LC_ALL=C sed -E '/^[[:space:]]*#/!{
    /\[ -n "\$\{SD_BUILD_RUN:-\}" \] \|\| /!s~(^|[[:space:];&|({])((\.|source)[[:space:]]+["'\'']?[^"'\''[:space:];&|]*\.config/shell/env\.sh["'\'']?)([[:space:]]*([;&|)<>]|$)|[[:space:]]+[#0-9])~\1{ [ -n "${SD_BUILD_RUN:-}" ] || \2; }\4~
  }' "$1"
}

# Renames a finished copy over the file a symlink leads to, and only while
# the file still yields that copy: a save in between wins, and the next run
# guards it. cp -p first, so the copy never has a wider mode than the file.
builder_guard_write() { # file
  bg_file=$(readlink -f "$1") || return 1
  bg_tmp="$bg_file.sd15150.$$"
  if cp -p "$bg_file" "$bg_tmp" && builder_guarded "$bg_file" > "$bg_tmp" &&
      builder_guarded "$bg_file" | cmp -s - "$bg_tmp" && mv -f "$bg_tmp" "$bg_file"; then
    return 0
  fi
  rm -f "$bg_tmp"
  return 1
}

# ~/.bash_profile gets a missing loader: it is machine-local, and without one
# a bash login shell sees none of the credential layer. ~/.zshenv is a
# captured dotfile, and doctor names one without a loader.
shell_env_loader() { # dotfile
  se_file="$HOME/$1"
  if ! LC_ALL=C grep -Eq '^[[:space:]]*[^#[:space:]].*config/shell/env\.sh' "$se_file" 2>/dev/null; then
    [ "$1" = .bash_profile ] || return 0
    echo "  MISSING ~/$1 loader for ~/.config/shell/env.sh"
    # The leading newline ends a last line that has none.
    if run_ok backup_file "$se_file"; then
      # shellcheck disable=SC2016 # the login shell expands it
      run sh -c 'printf "\n%s\n" "$1" >> "$2"' sh \
        '[ -f "$HOME/.config/shell/env.sh" ] && { [ -n "${SD_BUILD_RUN:-}" ] || . "$HOME/.config/shell/env.sh"; }' "$se_file"
    fi
  elif ! builder_guarded "$se_file" | cmp -s - "$se_file"; then
    echo "  DIFFERS ~/$1 loads ~/.config/shell/env.sh in a builder's shell too"
    if run_ok backup_file "$se_file"; then
      run builder_guard_write "$se_file"
    fi
  elif LC_ALL=C grep -Eq '^[[:space:]]*[^#[:space:]].*SD_BUILD_RUN' "$se_file"; then
    echo "  ok      ~/$1 loads ~/.config/shell/env.sh, but not in a builder"
  else
    echo "  DIFFERS ~/$1 names ~/.config/shell/env.sh in a form this stage cannot guard; skip it by hand where SD_BUILD_RUN is set"
  fi
}

stage_shell() {
  echo "== shell"

  # brew may be installed but not on PATH yet (fresh machine, this stage before
  # any shell rc exists) — the prefix per architecture is fixed, so look there
  # before concluding it is absent.
  if ! command -v brew >/dev/null 2>&1; then
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
      if [ -x "$b" ]; then
        eval "$(bound_step 60 "$b" shellenv)"
        break
      fi
    done
  fi
  if ! command -v brew >/dev/null 2>&1; then
    # NONINTERACTIVE skips the installer's confirmation prompt; it still
    # needs sudo internally, so on a no-admin machine this fails and the
    # stage reports MISSING rather than half-converting.
    # shellcheck disable=SC2016 # the inner bash expands it
    run bound_step 1800 /bin/bash -c 'NONINTERACTIVE=1 /bin/bash -c "$(curl -fsSL --max-time 300 https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
      [ -x "$b" ] && eval "$(bound_step 60 "$b" shellenv)" && break
    done
  fi
  if ! command -v brew >/dev/null 2>&1; then
    echo "  brew MISSING — install failed or dry run; https://brew.sh, then re-run: $(basename "$SELF") update shell --apply"
    return 0
  fi
  echo "  ok      brew present ($(command -v brew))"

  BREW_BASH="$(bound_step 60 brew --prefix)/bin/bash"
  if [ -x "$BREW_BASH" ]; then
    echo "  ok      brew bash installed ($BREW_BASH)"
  else
    echo "  MISSING brew bash ($BREW_BASH)"
    run bound_step 1800 brew install bash
    if [ "$APPLY" -eq 1 ] && [ ! -x "$BREW_BASH" ]; then
      echo "  FAIL    brew install bash did not produce $BREW_BASH"
      return 0
    fi
  fi

  # chsh refuses a shell not listed in /etc/shells, and that file is
  # root-owned — the one genuinely privileged step here, so it rides the
  # DEFER machinery like every other sudo action.
  if grep -qx "$BREW_BASH" /etc/shells 2>/dev/null; then
    echo "  ok      $BREW_BASH in /etc/shells"
  else
    echo "  MISSING $BREW_BASH in /etc/shells"
    # The command, not "add it to /etc/shells": a deferred line is printed
    # for the operator to paste, and the MISSING line above is the why
    # (sd:8609).
    sudo_run "sudo sh -c 'echo $BREW_BASH >> /etc/shells'" sh -c "echo $BREW_BASH >> /etc/shells"
  fi

  # dscl, not $SHELL: $SHELL is what this process inherited, which after a
  # chsh in the same run is exactly the stale value.
  me="$(id -un)"
  current="$(dscl . -read "$DS_USERS/$me" UserShell 2>/dev/null | awk '{print $2}')"
  if [ "$current" = "$BREW_BASH" ]; then
    echo "  ok      login shell is brew bash"
  else
    echo "  DIFFERS login shell is ${current:-unset} — want $BREW_BASH"
    # sudo chsh rather than bare chsh: chsh for one's own account prompts
    # for the account password interactively, which no unattended run can
    # answer; sudo (cached or NOPASSWD) makes it non-interactive, and on a
    # no-sudo machine it defers visibly instead of hanging on a prompt.
    # The DIFFERS line above carries the from and to, so the deferred line
    # stays a command the operator can paste (sd:8609).
    sudo_run "sudo chsh -s $BREW_BASH $me" chsh -s "$BREW_BASH" "$me"
  fi

  # The dotfiles stage does the same for ~/.zshenv, once it has installed it.
  shell_env_loader .bash_profile
}
