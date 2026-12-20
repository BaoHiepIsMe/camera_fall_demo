"""Unit tests with synthetic skeletons. Run: python -m unittest -v"""

import math
import unittest
from typing import List, Tuple

from fall_detector import Detection, FallConfig, FallDetector, FallEvent
from simple_tracker import SimpleTracker

FPS = 30
TORSO = 80.0
HEAD = 40.0
LEGS = 80.0
HALF_W = 20.0

# (angle_deg, hip_y). Standing hip at y=170 -> feet on the ground at y=250.
STAND = (0.0, 170.0)
LIE = (90.0, 235.0)


def person(angle: float, hip_y: float, hx: float = 300.0, keypoints_ok: bool = True) -> Detection:
    a = math.radians(angle)
    ux, uy = math.sin(a), math.cos(a)  # direction shoulder -> hip
    hip = (hx, hip_y)
    sh = (hx - TORSO * ux, hip_y - TORSO * uy)
    head = (sh[0] - HEAD * ux, sh[1] - HEAD * uy)
    feet = (hip[0] + LEGS * ux, hip[1] + LEGS * uy)
    px, py = uy, -ux  # perpendicular, for body width
    pts = [head, feet]
    for base in (sh, hip):
        pts.append((base[0] + HALF_W * px, base[1] + HALF_W * py))
        pts.append((base[0] - HALF_W * px, base[1] - HALF_W * py))
    bbox = (
        min(p[0] for p in pts),
        min(p[1] for p in pts),
        max(p[0] for p in pts),
        max(p[1] for p in pts),
    )
    conf = 0.9 if keypoints_ok else 0.0
    kpts = [(0.0, 0.0, 0.0)] * 17
    kpts[5] = (sh[0] + HALF_W * px, sh[1] + HALF_W * py, conf)
    kpts[6] = (sh[0] - HALF_W * px, sh[1] - HALF_W * py, conf)
    kpts[11] = (hip[0] + HALF_W * px, hip[1] + HALF_W * py, conf)
    kpts[12] = (hip[0] - HALF_W * px, hip[1] - HALF_W * py, conf)
    return Detection(1, bbox, kpts)


Segment = Tuple[float, Tuple[float, float], Tuple[float, float]]


def run(segments: List[Segment], keypoints_ok: bool = True, cfg: FallConfig = None):
    det = FallDetector(cfg)
    events: List[FallEvent] = []
    t = 0.0
    for duration, start, end in segments:
        steps = max(1, int(duration * FPS))
        for i in range(steps):
            k = i / steps
            angle = start[0] + (end[0] - start[0]) * k
            hip_y = start[1] + (end[1] - start[1]) * k
            events += det.update(t, [person(angle, hip_y, keypoints_ok=keypoints_ok)])
            t += 1.0 / FPS
    return events


class FallDetectorTest(unittest.TestCase):
    def test_fast_fall_then_stay_down_alerts_once(self):
        events = run([(1.0, STAND, STAND), (0.4, STAND, LIE), (5.0, LIE, LIE)])
        self.assertEqual(len(events), 1)
        self.assertGreaterEqual(events[0].drop_ratio, 0.25)
        self.assertLessEqual(events[0].transition_s, 1.0)

    def test_slow_lying_down_is_not_a_fall(self):
        events = run([(1.0, STAND, STAND), (6.0, STAND, LIE), (5.0, LIE, LIE)])
        self.assertEqual(events, [])

    def test_fast_fall_but_gets_up_quickly_is_cancelled(self):
        events = run(
            [
                (1.0, STAND, STAND),
                (0.4, STAND, LIE),
                (1.0, LIE, LIE),
                (0.6, LIE, STAND),
                (3.0, STAND, STAND),
            ]
        )
        self.assertEqual(events, [])

    def test_bending_over_is_not_a_fall(self):
        bend = (60.0, 175.0)
        events = run(
            [(1.0, STAND, STAND), (0.4, STAND, bend), (3.0, bend, bend), (1.0, bend, STAND)]
        )
        self.assertEqual(events, [])

    def test_sitting_down_is_not_a_fall(self):
        sit = (0.0, 210.0)
        events = run([(1.0, STAND, STAND), (0.5, STAND, sit), (6.0, sit, sit)])
        self.assertEqual(events, [])

    def test_staying_down_does_not_repeat_alert(self):
        events = run([(1.0, STAND, STAND), (0.4, STAND, LIE), (60.0, LIE, LIE)])
        self.assertEqual(len(events), 1)

    def test_second_fall_inside_cooldown_is_suppressed(self):
        events = run(
            [
                (1.0, STAND, STAND),
                (0.4, STAND, LIE),
                (3.0, LIE, LIE),
                (0.8, LIE, STAND),
                (3.0, STAND, STAND),
                (0.4, STAND, LIE),
                (4.0, LIE, LIE),
            ]
        )
        self.assertEqual(len(events), 1)

    def test_second_fall_after_cooldown_alerts_again(self):
        events = run(
            [
                (1.0, STAND, STAND),
                (0.4, STAND, LIE),
                (3.0, LIE, LIE),
                (0.8, LIE, STAND),
                (35.0, STAND, STAND),
                (0.4, STAND, LIE),
                (4.0, LIE, LIE),
            ]
        )
        self.assertEqual(len(events), 2)

    def test_person_seen_already_lying_is_not_a_fall(self):
        events = run([(8.0, LIE, LIE)])
        self.assertEqual(events, [])

    def test_bbox_fallback_when_keypoints_missing(self):
        events = run(
            [(1.0, STAND, STAND), (0.4, STAND, LIE), (5.0, LIE, LIE)],
            keypoints_ok=False,
        )
        self.assertEqual(len(events), 1)

    def test_stale_tracks_are_dropped(self):
        det = FallDetector()
        det.update(0.0, [person(*STAND)])
        self.assertEqual(len(det.states()), 1)
        det.update(10.0, [])
        self.assertEqual(det.states(), {})


class SimpleTrackerTest(unittest.TestCase):
    def test_keeps_id_for_moving_person_and_new_id_for_new_person(self):
        tr = SimpleTracker()
        self.assertEqual(tr.update([(100, 100, 160, 300)]), [1])
        self.assertEqual(tr.update([(105, 100, 165, 300)]), [1])
        ids = tr.update([(110, 100, 170, 300), (500, 100, 560, 300)])
        self.assertEqual(ids, [1, 2])

    def test_lost_person_gets_new_id_after_timeout(self):
        tr = SimpleTracker(max_missed=2)
        tr.update([(100, 100, 160, 300)])
        for _ in range(4):
            tr.update([])
        self.assertEqual(tr.update([(100, 100, 160, 300)]), [2])


if __name__ == "__main__":
    unittest.main()
