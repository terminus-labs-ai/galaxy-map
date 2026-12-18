"""tests/unit/test_pointer_width.py (PROPOSAL) — gmap-151, defect 1 (D pass 1).

AC2-r1 (case table, spec clause Wanted 2): "sidebar rendering after that
failed read | exactly one error line drawn and its text contains 'see ' +
the log path".  The bead body's Wanted 2: "The sidebar keeps a single short
error line that ends with the log path (for example `Refresh failed (see
~/.local/state/gmap/errors.log); starts disabled`)".

Defect 1 (D pass 1) is that at the SHIPPED draw width the drawn slice of
that line never ENDED with the log path: the tail "); starts disabled" was
cut at every reachable path length (the old composition's head+tail overhead
of 34 cells left room for a path under 23 cells, while the default path is
~30), and a pointer wider than the pane was clipped from the END — the path
itself was cut mid-string.

This test pins the repaired behaviour at production-length paths:

- at the shipped 57-cell draw width (palette.width = min(WIDTH=58,
  screen-1), the pane pinned to 58 by resize-pane -x), the drawn slice
  carries the FULL "see " + log path and ENDS with the log path;
- at a pane too narrow for the pointer, the visible slice is front-dropped
  and still ends at the TAIL of the path (the path is never clipped
  mid-string), leads with "see " whenever the pane has room for the label
  plus the path's tail, and never shows the head "Refresh failed" or the
  flag tail "; starts disabled".

The line is composed by sidebar.pointer_line (the production function the
draw hunk calls) and the drawn slice goes through the same cells() math the
pane uses, so the assertions pin the whole producer->consumer seam.
"""
import sys
import unittest
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.

from gmap import sidebar  # noqa: E402

# A realistic-length log path: 43 cells (>= 40), the same shape as the
# default $HOME/.local/state/gmap/errors.log.
DEEP_PATH = "/home/user-123/.local/state/gmap/errors.log"
# "see " + that path: 47 cells.
DEEP_POINTER = "see " + DEEP_PATH


class PointerWidth(unittest.TestCase):
    """AC2-r1 at production path lengths: the drawn slice of the single
    error line ends with the log path whenever it can fit, and a pane too
    narrow for the pointer still leads with "see " + the tail of the path
    (front-dropped), never the head or the flag tail."""

    def _drawn(self, path, width):
        """The slice the pane shows: what palette.draw hands addnstr.

        pointer_line pre-clips from the front; clipped() then applies the
        pane's cell math (wide glyphs) exactly as at sidebar.py's draw hunk.
        """
        text, visible = sidebar.pointer_line(Path(path), width)
        return sidebar.clipped(visible, width)

    def test_shipped_width_drawing_ends_with_the_full_pointer(self):
        # (i) A realistic-length log path (>= 40 cells) at the SHIPPED draw
        # width (57 cells: palette.width = min(WIDTH=58, screen-1)).  The
        # head+tail overhead (34 cells) left room for a path under 23 cells —
        # the old composition therefore never showed "; starts disabled"
        # with the full pointer, and ended mid-path when the pointer was
        # wider than the pane.  AC2 says the line ends with the log path.
        self.assertGreaterEqual(len(DEEP_PATH), 40,
                                "fixture path must be production-length")
        drawn = self._drawn(DEEP_PATH, sidebar.WIDTH - 1)  # 57 cells
        self.assertEqual(drawn, DEEP_POINTER,
                         "at the shipped width the drawn slice is the full "
                         "pointer, ending with the log path; got %r" % drawn)
        self.assertIn("see " + DEEP_PATH, drawn)
        self.assertTrue(drawn.endswith(DEEP_PATH),
                        "AC2: the line ends with the log path")

    def test_pointer_wider_than_pane_keeps_see_prefix_and_ends_at_path_tail(self):
        # (ii) A pane too narrow for the 47-cell pointer: the visible slice
        # is front-dropped, so it ENDS at the tail of the path — the path is
        # never clipped mid-string (defect 1) — and it leads with "see "
        # whenever the pane has room for the label + the path's tail.
        # Neither the head "Refresh failed" nor the flag tail
        # "; starts disabled" is drawn: they explain nothing without the
        # path.
        # At exactly the pointer's width (47) the front drop is a no-op: the
        # whole pointer, label included, reaches the pane.
        for width in (47,):
            drawn = self._drawn(DEEP_PATH, width)
            self.assertEqual(len(drawn), width,
                             "the slice fills the pane at %d" % width)
            self.assertTrue(drawn.startswith("see "),
                            "the front drop keeps the 'see ' label at %d "
                            "cells; got %r" % (width, drawn))
            self.assertEqual(drawn, DEEP_POINTER[-width:],
                             "the slice is the last %d cells of the pointer "
                             "(ending at the path's tail); got %r" % (width, drawn))
            self.assertNotIn("Refresh failed", drawn)
            self.assertNotIn("; starts disabled", drawn)
        # One cell narrower (46) and below: the front drop loses "see " —
        # and the slice STILL ends at the tail of the path, never mid-path.
        for width in (46, 30, 24, 20, 11):
            drawn = self._drawn(DEEP_PATH, width)
            self.assertEqual(drawn, DEEP_POINTER[-width:],
                             "the slice is the last %d cells of the pointer; "
                             "got %r" % (width, drawn))
            self.assertFalse(drawn.startswith("see "))
            self.assertTrue(drawn.endswith("errors.log"),
                            "even below the label's reach the slice ends "
                            "at the path's tail; got %r" % drawn)

    def test_short_path_draws_pointer_line_without_flag(self):
        # A path short enough that the full intended line (head + pointer +
        # flag tail, 34 cells of overhead) cannot fit the 57-cell pane: the
        # flag tail goes with the head, and the line is exactly "see " +
        # path — the complete pointer, unclipped, ending at the path.
        short = "/tmp/g/x/gmap/errors.log"  # 24 cells
        text, _ = sidebar.pointer_line(Path(short), sidebar.WIDTH - 1)
        self.assertEqual(text, "see %s" % short)
        self.assertEqual(self._drawn(short, sidebar.WIDTH - 1), text)

    def test_complete_line_only_when_it_fits(self):
        # A pane wide enough for the whole intended line (a 70-cell pane):
        # the complete line is drawn, head to tail, unmodified.
        short = "/tmp/g/x/gmap/errors.log"
        text, _ = sidebar.pointer_line(Path(short), 70)
        self.assertEqual(text,
                         "Refresh failed (see %s); starts disabled" % short)
        self.assertEqual(self._drawn(short, 70), text)
