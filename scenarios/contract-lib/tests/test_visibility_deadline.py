"""The first observed count must arrive by the deadline of its earliest outstanding click."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks


class VisibilityTests(unittest.TestCase):
    def test_in_time_at_boundary_and_late_response(self):
        ctx = Mock()
        ctx.stats.return_value = (None, {"totalClicks": 1})
        with patch.object(checks.time, "monotonic", side_effect=[4.8, 5.0]):
            self.assertEqual(checks._await_clicks(ctx, "code", [0])["totalClicks"], 1)
        self.assertAlmostEqual(ctx.stats.call_args.kwargs["seconds"], 0.2)
        with patch.object(checks.time, "monotonic", side_effect=[4.8, 5.001]):
            with self.assertRaises(checks.CheckFailed):
                checks._await_clicks(ctx, "code", [0])

    def test_late_first_click_cannot_borrow_the_second_deadline(self):
        ctx = Mock()
        ctx.stats.return_value = (None, {"totalClicks": 2})
        with patch.object(checks.time, "monotonic", side_effect=[4.9, 5.2]):
            with self.assertRaises(checks.CheckFailed):
                checks._await_clicks(ctx, "code", [0, 2])

    def test_second_click_has_its_own_window(self):
        ctx = Mock()
        ctx.stats.side_effect = [(None, {"totalClicks": 1}), (None, {"totalClicks": 2})]
        with patch.object(checks.time, "sleep"), patch.object(
                checks.time, "monotonic", side_effect=[4.5, 4.6, 6.8, 6.9]):
            self.assertEqual(checks._await_clicks(ctx, "code", [0, 2])["totalClicks"], 2)
