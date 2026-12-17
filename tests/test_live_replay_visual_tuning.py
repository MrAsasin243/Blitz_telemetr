from __future__ import annotations

import unittest
from pathlib import Path


class LiveReplayVisualTuningTests(unittest.TestCase):
    def test_graphite_theme_and_marker_overlay_are_present(self) -> None:
        page = Path(__file__).resolve().parents[1] / "wotb_telemetry" / "dashboard.html"
        html = page.read_text(encoding="utf-8")
        self.assertIn("filter: grayscale(1)", html)
        self.assertIn('id="lr-marker-canvas"', html)
        self.assertIn("function drawLiveVehicleOverlay()", html)

    def test_only_current_marker_is_smoothed(self) -> None:
        page = Path(__file__).resolve().parents[1] / "wotb_telemetry" / "dashboard.html"
        html = page.read_text(encoding="utf-8")
        self.assertIn("function updateLiveVehicleMotion(previousPayload, nextPayload)", html)
        self.assertIn("function updateLiveTrailMotion(previousPayload, nextPayload, now)", html)
        self.assertIn("trailAnimations", html)
        self.assertIn("function animateLiveVehicleOverlay()", html)
        self.assertIn("historical trajectory below remains the exact observed point stream", html)
        self.assertIn("delete live.motion[id]", html)


if __name__ == "__main__":
    unittest.main()
