"""gmap-164: the refresh's tracker reads run concurrently (each bd call has a
fixed cost over a slow link), and tracker.selected's wisp read overlaps its
list read.  Barriers prove the overlap: sequential execution deadlocks and
raises BrokenBarrierError."""
import sys
import threading
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from gmap import sidebar, tracker  # noqa: E402


class TrackerReads(TestCase):
    def test_the_three_reads_overlap(self):
        barrier = threading.Barrier(3, timeout=5)

        def blocked(sentinel):
            def call(root):
                barrier.wait()
                return sentinel
            return call

        with patch("gmap.tracker.selected", side_effect=blocked("selected")), \
                patch("gmap.tracker.open_records", side_effect=blocked("opened")), \
                patch("gmap.sidebar.children_of", side_effect=blocked("children")):
            self.assertEqual(sidebar.tracker_reads(Path("/root"), True),
                             ("selected", "opened", "children"))

    def test_without_a_ledger_the_open_read_is_skipped(self):
        barrier = threading.Barrier(2, timeout=5)

        def blocked(sentinel):
            def call(root):
                barrier.wait()
                return sentinel
            return call

        with patch("gmap.tracker.selected", side_effect=blocked("selected")), \
                patch("gmap.tracker.open_records") as opened, \
                patch("gmap.sidebar.children_of", side_effect=blocked("children")):
            self.assertEqual(sidebar.tracker_reads(Path("/root"), False),
                             ("selected", None, "children"))
        opened.assert_not_called()

    def test_a_failed_selected_read_raises(self):
        with patch("gmap.tracker.selected", side_effect=ValueError("tracker down")), \
                patch("gmap.tracker.open_records", return_value=[]), \
                patch("gmap.sidebar.children_of", return_value={}):
            with self.assertRaisesRegex(ValueError, "tracker down"):
                sidebar.tracker_reads(Path("/root"), True)


class SelectedReadsOverlap(TestCase):
    def test_the_wisp_read_overlaps_the_list_read(self):
        barrier = threading.Barrier(2, timeout=5)

        def read(root, *args):
            barrier.wait()
            return {"wisps": []} if "wisp" in args else []

        with patch("gmap.tracker.read", side_effect=read):
            self.assertEqual(tracker.selected(Path("/root"), live=()), [])

    def test_the_live_id_read_overlaps_the_list_and_wisp_reads(self):
        barrier = threading.Barrier(3, timeout=5)

        def read(root, *args):
            barrier.wait()
            return {"wisps": []} if "wisp" in args else []

        with patch("gmap.tracker.read", side_effect=read):
            self.assertEqual(tracker.selected(Path("/root"), live={"x-1"}), [])
