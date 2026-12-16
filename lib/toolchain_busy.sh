# shellcheck shell=sh
# Whether a gate or a build runs, asked before an Xcode or Command Line
# Tools install, which swaps the compiler under it (sd:14307, sd:14358).
# Source it after lib/bounded.sh; it defines one function and one variable.
#
#   if [ "$id" = "$ST_XCODE_ID" ] && st_toolchain_busy "$ROOT/lib"; then
#     echo "deferred: $ST_BUSY_WHY"
#   fi

# shellcheck disable=SC2034 # read by the callers
ST_XCODE_ID=497799835  # Xcode's App Store id

# st_toolchain_busy LIB: succeed, with ST_BUSY_WHY set, while a gate holds
# or waits for a slot or a compiler runs, and when neither can be told. Ask
# right before each install, as a gate can start during the one before. A
# machine with no command pack has no gates. LIB is this folder, which a
# sourced file cannot name. stdin is not the caller's list.
st_toolchain_busy() {
    _tb_sd="${SD_PACK_ROOT:-$HOME/repos/platypeeps/sd-workflow}/bin/sd"
    if [ -x "$_tb_sd" ]; then
        ST_BUSY_WHY="the gate status could not be read"
        _tb_json=$(st_step 60 "$_tb_sd" gate status --json 2>/dev/null < /dev/null) || return 0
        _tb_rc=0
        _tb_gates=$(printf '%s\n' "$_tb_json" | python3 "$1/gate_busy.py") || _tb_rc=$?
        case $_tb_rc in
            0) ST_BUSY_WHY="a gate runs or waits ($_tb_gates)"; return 0 ;;
            3) ;;
            *) return 0 ;;
        esac
    fi
    _tb_rc=0
    st_step 30 pgrep -x 'cargo|rustc|clang|swift-build|xcodebuild' > /dev/null < /dev/null || _tb_rc=$?
    # shellcheck disable=SC2034 # read by the callers
    case $_tb_rc in
        0) ST_BUSY_WHY="a build runs" ;;
        1) return 1 ;;
        *) ST_BUSY_WHY="the process list could not be read" ;;
    esac
}
