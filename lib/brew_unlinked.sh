# shellcheck shell=sh
# Readers of a `brew doctor` output. Source it; it defines functions and runs
# nothing else.
#
#   . "$DIR/../lib/brew_unlinked.sh"
#   st_unlinked_kegs "$tmp/doctor" | while read -r keg; do ...
#
# local-brew-doctor links the unlinked kegs; local-repo-sync names an unlinked
# python when the pack's make setup fails (sd:4864). local-brew-doctor and
# machine-setup's doctor drop the Intel platform warning and a rust unlinked
# beside rustup. One parser each, so they agree.

# The warning's heading: Homebrew reworded it on 2026-12-22, and a machine that
# has not updated prints the older one (sd:15567).
ST_UNLINKED_HEAD='^Warning: (You have unlinked kegs|Some kegs in your Cellar are not linked)'

# st_unlinked_kegs FILE: print each unlinked keg in doctor output FILE, one per
# line. Prints nothing, and succeeds, when the output lists none. The list is
# the indented lines right after `Run \`brew link\` on these:`: Homebrew puts
# blank lines before it (sd:10699) and an indented support-tier URL after it.
st_unlinked_kegs() {
    awk -v head="$ST_UNLINKED_HEAD" '/^Warning:/ { inblk = $0 ~ head; inlist = 0; next }
      inblk && /^Run `brew link` on these:/ { inlist = 1; next }
      inlist && /^  [A-Za-z0-9]/ { sub(/^ +/, ""); sub(/ +$/, ""); print; next }
      { inlist = 0 }' "$1"
}

# st_drop_platform_warning [FILE]: print doctor output FILE, or stdin, less
# Homebrew's Intel x86_64 warning. Homebrew dropped Intel in September 2026
# and warns on every Intel Mac; no fix clears it, so it is no finding
# (sd:4785, sd:4943). Run it on an answered output only: it can leave a
# warning exit with no warning.
st_drop_platform_warning() {
    awk '/^Warning:/ { skip = /^Warning: You are using macOS on Intel x86_64\./ } !skip' "$@"
}

# st_drop_same_name_warnings [FILE]: print doctor output FILE, or stdin, less
# the two warnings that a tap shares names with core: a tap in use is meant
# to be there, and nothing clears them while it is (sd:16074).
st_drop_same_name_warnings() {
    awk '/^Warning:/ { skip = /^Warning: The following (formulae|casks) have the same name as core / } !skip' "$@"
}

# st_warning_lines [FILE]: print one line per warning in doctor output FILE,
# or stdin: its first line and up to five names it lists. A name is an
# indented single word, or a keg with its conflicts; a command or URL is not.
st_warning_lines() {
    awk '
      function flush() { if (w != "") print w (n ? ": " names : "") (n > 5 ? ", ..." : "") }
      /^Warning:/ { flush(); w = $0; sub(/^Warning: */, "", w); sub(/[.:]$/, "", w)
                    if (w == "") w = "unnamed warning"
                    names = ""; n = 0; next }
      /^  [^ ]+( \(conflicts with .*\))?$/ && !/:\/\// {
        if (++n <= 5) names = names (n > 1 ? ", " : "") substr($0, 3) }
      END { flush() }' "$@"
}

# st_drop_unlinked_keg KEG [FILE]: print doctor output FILE, or stdin, less
# KEG's line in the unlinked kegs warning, and less the warning when it lists
# no other keg. A second list, of kegs whose conflicts are linked, stays
# (sd:15567). KEG matches a whole line, never a part of one. The warning
# ends at the first line after its list that is no keg, blank line or second
# list, so no other keg drops with KEG (sd:16074). A dropped warning
# takes the text after its list, to the next warning, with it, as
# st_drop_platform_warning does: Homebrew's support-tier footer after it
# read as part of the warning before it (sd:10734).
st_drop_unlinked_keg() {
    st_keg_line="  $1"; shift
    awk -v k="$st_keg_line" -v head="$ST_UNLINKED_HEAD" '
      function flush() { if (keep) printf "%s", buf; else if (inblk) drop = 1
                         buf = ""; inblk = inlist = 0 }
      /^Warning:/ { flush(); drop = 0; inblk = $0 ~ head; keep = 0 }
      inblk && /^`brew link` cannot be run on these/ {
        if (!keep) sub(/Run `brew link` on these:\n+$/, "", buf)
        keep = 1; buf = buf $0 "\n"; next }
      inlist && !/^$/ && (!/^  [^ ]/ || /:\/\//) { flush() }
      drop { next }
      !inblk { print; next }
      /^Run `brew link` on these:/ { inlist = 1 }
      inlist && $0 == k { next }
      inlist && /^  [^ ]/ { keep = 1 }
      { buf = buf $0 "\n" }
      END { flush() }' "$@"
}
