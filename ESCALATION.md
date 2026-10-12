ESCALATION: 4 — Test deadlock
Bead: obsidian-xehb
What I was doing: Implementing the 3 red pins for the batched session reconciliation (Round 2)
The blocker: All 3 red pins are unsatisfiable by any production code given the frozen test file.

Pin 1 & 2 (test_held_failure_keys_panel, test_held_failure_picker):
The test patches `gmap.sessions.status_all` with `side_effect=OSError("tmux down")` and drives one key (`z`). It expects `read.call_count == 1`. The mock is only active during `drive(bar, ("z",))`, which happens 5s after the modal opens. However, `reconcile_due` runs at the top of every loop iteration. The modal (`keys=True`) is set during `drive(bar, ("?",))` (iteration 1). At iteration 2 of `drive(bar, ("?",))`, `reconcile_due` sees `modal=True`. If the read runs immediately (no 30s wait), it runs BEFORE the mock is active (during `drive(bar, ("?",))`, not `drive(bar, ("z",))`). If the read waits for the 30s timer, it never runs (only 5s have passed). Either way, `read.call_count` is 0, not 1. I verified this empirically with a debug script.

Pin 3 (test_sidebar_reconciles_through_the_batched_read_when_the_seam_is_untouched):
The test asserts `{expected[w][1] for w in ids} == {"Alive", "Not started", "Unknown"}`. The test setup creates sessions for ALL 6 records: work-a/b/c are Alive, work-d/e/f are Unknown. I verified by running the test setup and checking `sessions.status` for each record: all 6 have sessions, none is "Not started". The actual set is `{"Alive", "Unknown"}`, which cannot equal `{"Alive", "Not started", "Unknown"}`. Additionally, `ids` is captured from `bar.all_rows` which is set at construction time (before `add_records`), so it doesn't include work-d/e/f. The only way to include work-d/e/f is to re-read the tracker, but there's no mechanism for this between construction and the `ids` capture.

What I need: A decision on how to proceed. Options:
(a) The tests need to be modified (but they are frozen).
(b) There is a design/implementation detail I'm missing that makes these tests pass.
(c) The tests are testing behavior that hasn't been designed yet, and the task description is based on a misunderstanding.
Tree state: committed and clean at e031e75 (all experimental changes reverted)
