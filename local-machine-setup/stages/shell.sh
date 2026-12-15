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

  if grep -q 'config/shell/env.sh' "$HOME/.bash_profile" 2>/dev/null; then
    echo "  ok      ~/.bash_profile loads ~/.config/shell/env.sh"
  else
    # ~/.bash_profile is machine-local (never captured), so converge it here
    # rather than just warning: without the loader a bash login shell sees
    # none of the credential layer.
    echo "  MISSING ~/.bash_profile loader for ~/.config/shell/env.sh"
    run sh -c "printf '%s\n' '[ -f \"\$HOME/.config/shell/env.sh\" ] && . \"\$HOME/.config/shell/env.sh\"' >> \"\$HOME/.bash_profile\""
  fi
}
