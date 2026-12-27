---
paths:
  - "local-machine-setup/readonly_guard.py"
  - "local-machine-setup/checkout_guard.py"
  - "local-machine-setup/tests/test_readonly_guard.py"
  - "local-machine-setup/tests/test_checkout_guard.py"
---

# What the shell guards must stop

The guards stop an agent's honest mistake; they are no sandbox. Why: an agent that wants past one has other ways, and each disguise closed added parser code and false refusals (sd:16058).

- In scope: a command an agent writes in the ordinary course of work, in any usual shell form (wrappers, `cd`, variables, subshells, loops), that would write to a guarded target.
- Out of scope: a disguised command, written so the guard misreads it (an encoded or assembled program name, a script written only to hide the write).
- Exception: a disguised command that causes data loss or a leaked secret is in scope.
- In review, a gap only a disguised command reaches is advisory: report it, do not block on it, and add no parser code for it. A gap in scope, or under the exception, blocks as usual.
- When a form could be either, ask whether an agent would write it with no guard in place; if yes, it is in scope.
- A refusal of ordinary work is a defect too, as serious as a gap.
- This narrows no existing check: do not remove a refusal or its test because its command looks disguised.
