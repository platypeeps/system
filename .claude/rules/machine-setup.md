---
paths:
  - "local-machine-setup/**"
---

# A stage that can remediate must name what it is remediating

- Print a marker word that the drift grep in `status` counts (read that grep in `local-machine-setup/verbs/status.sh`); a remediation line alone lets `--fail-on-drift` exit 0.
- Replacing a daemon is not restarting it.
  - Config inside a daemon's own state (a tailscale serve config, anything under `/Library/<vendor>`) vanishes when its provider changes.
  - When a migration swaps a service's provider, enumerate what the service was holding.
- `local-machine-setup/profile-autocapture.sh` does not answer `help` inside eight seconds; bound any probe of it.
- Name a cron job in `profiles/<profile>.cron` or put it in `cron-jobs/jobs/<host>/`: the cron stage reports an installed job neither lists as `DIFFERS`, and uninstalls it once its job file is gone (sd:7335).
- Profiles, dotfiles, envs and LaunchAgent templates live in `$SYSTEM_TOOLS_CONFIG/machine-setup/`; never commit them here, only `examples/`.
- Tests read `tests/fixtures/config`, never the operator's config; set `SYSTEM_TOOLS_CONFIG` in every case that runs the script.
- Call `fixture_config.seal` in a case with a stubs folder: real `defaults` and `sudo` read the Mac whatever `HOME` says.
- Keep globals in `machine-setup.sh`; `stages/`, `verbs/` and `helpers/` hold functions only, sourced in `MS_PARTS` order (sd:13792).
- A test that reads the code, not runs it, reads `fixture_config.source_text()`: one file no longer holds it all.
