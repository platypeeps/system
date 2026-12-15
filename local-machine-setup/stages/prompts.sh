# shellcheck shell=sh disable=SC2034,SC2154 # globals cross the sourced files
# Sourced by machine-setup.sh: the prompts stage. Its globals live in the
# entrypoint; its helpers there or in a file sourced with it (sd:13792).

# The shared agent system prompt, distributed into every coding agent's global
# instructions file. Delegates: local-agent-prompt owns the marker handling and
# knows which file each tool actually reads.
stage_prompts() {
  echo "== prompts"
  if [ -x "$ROOT/local-agent-prompt/agent-prompt.sh" ]; then
    if [ "$APPLY" -eq 1 ]; then
      # The pipe hides the tool's exit status; the braces keep it (sd:3543).
      # Exit 2: blocks edited in place were left alone and every other
      # target written (sd:7845). Each waits for a person, as an in-place
      # dotfile does, and status asks for attention for its DIFFERS line
      # (sd:6730). Any other exit is a failure; output cannot tell, as a
      # target's read error goes to stderr only.
      ap_rc=0
      ap_out=$("$ROOT/local-agent-prompt/agent-prompt.sh" refresh --apply) || ap_rc=$?
      [ "$ap_rc" -eq 0 ] || [ "$ap_rc" -eq 2 ] ||
        ap_out="$ap_out
$(note_failure "agent-prompt.sh refresh --apply" "$ap_rc")"
      printf '%s\n' "$ap_out" | sed 's/^/  /'
    else
      "$ROOT/local-agent-prompt/agent-prompt.sh" status | sed 's/^/  /'
    fi
  else
    echo "  local-agent-prompt missing from the repo"
  fi
}
