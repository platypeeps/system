# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the obsidian stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# Report-only: community plugins are installed from inside Obsidian
# (Settings -> Community plugins), there is no sanctioned CLI. The vault
# gitignores .obsidian/ (it holds the Local REST API TLS key), so the
# profile manifest is the only portable record of the plugin set.
# The vault sits under ~/Documents, which the shell's TCC grant does not
# cover on this machine — the listing goes through python3 (which has
# Full Disk Access) instead of ls/find. PATH python3 (Homebrew) on purpose:
# it is the binary that actually holds the grant. Pinning to /usr/bin/python3
# looked tidier (its path survives brew upgrades) but macOS ignores user FDA
# grants for Xcode's python under launchd — tested 2026-08-29 as the bundle,
# the inner binary, toggled, and after a TCC reset; every variant fails.
stage_obsidian() {
  echo "== obsidian"
  entries=$(manifest obsidian)
  if [ -z "$entries" ]; then
    echo "  no Obsidian plugins in this profile"
    return 0
  fi
  vault="$(st_shared OBSIDIAN_VAULT)"
  if [ -z "$vault" ]; then
    echo "  SKIP    OBSIDIAN_VAULT not set (shared.env or the environment)"
    return 0
  fi
  py="${MACHINE_SETUP_PYTHON:-python3}"
  # Exit 1 is no vault; a vault with no plugins yet lists none. An empty
  # list used to read as no vault (sd:3548). Bounded: the vault may sit on a
  # synced or network folder that stalls (sd:4816); a timeout is no answer,
  # not a vault that is not there.
  ob_rc=0
  installed=$(bound_step 30 "$py" -c 'import pathlib, sys
vault = pathlib.Path(sys.argv[1]) / ".obsidian"
d = vault / "plugins"
try:
    if not vault.is_dir():
        sys.exit(1)
    names = sorted(p.name for p in d.iterdir() if p.is_dir()) if d.exists() else []
except OSError:
    sys.exit(1)
print("\n".join(names))' "$vault" 2>/dev/null) || ob_rc=$?
  if [ "$ob_rc" -eq 124 ]; then
    echo "  FAILED  the vault did not answer in time: $vault; its plugins were not checked"
    return 0
  elif [ "$ob_rc" -ne 0 ]; then
    echo "  SKIP    vault not found or unreadable: $vault (set OBSIDIAN_VAULT)"
    return 0
  fi
  echo "$entries" | while read -r p; do
    if echo "$installed" | grep -qx "$p"; then
      echo "  ok      plugin $p"
    else
      echo "  MISSING plugin $p — install in Obsidian: Settings -> Community plugins"
    fi
  done
  echo "$installed" | while read -r p; do
    [ -n "$p" ] || continue
    echo "$entries" | grep -qx "$p" \
      || echo "  extra   plugin $p (installed, not in profile — add it or remove the plugin)"
  done
}
