# `make check` runs every native suite: the local merge gate runs it through
# sd-check. tests/check.sh builds its own environment in .ci/ (gitignored).
.PHONY: check
check:
	sh tests/check.sh run

# `make test SUITE=<name>` runs one suite the way the gate runs it: that
# run_suite or macOS-only line, against the pack pin in .ci/pack, never
# the live checkout (sd:3534); the repository-wide checks stay in
# `make check` (sd:10177).
.PHONY: test
test:
	sh tests/check.sh suite "$(SUITE)"

# `make pack` fetches the pack pin into .ci/pack and runs no suite: a
# hand run that aims a suite at old code with a *_TEST_SCRIPT override
# runs unittest itself against that pin (lib/hand-run.sh, sd:11317).
.PHONY: pack
pack:
	sh tests/check.sh pack

# `make post-merge` runs in the hub checkout after the lane merges a PR
# here (pack sd:3566): move the checkout to the merge, rewrite stale agent
# prompt targets (it writes nothing current and refuses hand edits), then
# report service health so a stale build shows (sd:3568), waiting up to
# 30 s for the dashboard the refresh restarted (sd:9120). The lane ends
# the target at 600 s, so the refresh waits on the lanes alone, not on
# gates run by hand, and at most 420 s (sd:5799); then it defers with
# nothing moved, naming the busy lane, and exits 0, and the hub's follow
# job, which machine-setup installs on a hub, replays this target at the
# next gap (sd:13508); with that job not loaded, the refresh refuses.
.PHONY: post-merge
post-merge:
	REPO_SYNC_LANES_ONLY=1 REPO_SYNC_DRAIN_WAIT=420 sh local-repo-sync/repo-sync.sh refresh "$(CURDIR)"
	sh local-agent-prompt/agent-prompt.sh refresh --apply
	sh "$${SD_PACK_ROOT:-$$HOME/repos/platypeeps/sd-workflow}/dashboard/dashboard.sh" health --wait 30
