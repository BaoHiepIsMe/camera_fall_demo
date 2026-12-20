import os
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "server"))

import fall_features as ff  # noqa: E402
import fall_training as ft  # noqa: E402

# Stick figure in a body frame: x right, y DOWN, origin at the hips, height ~1.8.
BODY = np.array(
    [
        (0, -0.85), (-0.03, -0.88), (0.03, -0.88), (-0.07, -0.86), (0.07, -0.86),
        (-0.18, -0.65), (0.18, -0.65), (-0.22, -0.35), (0.22, -0.35),
        (-0.22, -0.08), (0.22, -0.08), (-0.1, 0.0), (0.1, 0.0),
        (-0.1, 0.45), (0.1, 0.45), (-0.1, 0.9), (0.1, 0.9),
    ],
    dtype=np.float32,
)


def pose(theta_deg, cx, cy, scale):
    t = np.radians(theta_deg)
    rot = np.array([[np.cos(t), -np.sin(t)], [np.sin(t), np.cos(t)]], dtype=np.float32)
    pts = (BODY @ rot.T) * scale + np.array([cx, cy], dtype=np.float32)
    kp = np.concatenate([pts, np.full((17, 1), 0.9, dtype=np.float32)], axis=1)
    box = np.array(
        [pts[:, 0].min(), pts[:, 1].min(), pts[:, 0].max(), pts[:, 1].max()],
        dtype=np.float32,
    )
    return box, kp


def synth_track(kind, onset=2.0, duration=7.0, fps=30, seed=0, scale=180.0):
    """kind: 'fall' (upright -> lying in 0.5 s), 'sleep' (lie down over 3 s), 'walk'."""
    rng = np.random.default_rng(seed)
    ts, boxes, kpts = [], [], []
    for i in range(int(duration * fps)):
        t = i / fps
        x = 300.0 + (60.0 * t if kind == "walk" else 0.0)
        theta, drop = 0.0, 0.0
        if kind == "fall" and t >= onset:
            p = min((t - onset) / 0.5, 1.0)
            theta, drop = 90.0 * p, 0.45 * scale * p
        if kind == "sleep" and t >= onset:
            p = min((t - onset) / 3.0, 1.0)
            theta, drop = 90.0 * p, 0.45 * scale * p
        box, kp = pose(theta, x, 250.0 + drop, scale)
        kp[:, :2] += rng.normal(0, 1.0, (17, 2)).astype(np.float32)
        ts.append(t)
        boxes.append(box)
        kpts.append(kp)
    return {
        "ts": np.array(ts),
        "bboxes": np.array(boxes, dtype=np.float32),
        "kpts": np.array(kpts, dtype=np.float32),
        "width": 640.0,
        "duration": duration,
    }


class ParseTests(unittest.TestCase):
    def test_parse_real_rows(self):
        a = ft.parse_classes(
            "Full T-shirt & Trousers, Falling from sitting on the chair. Left side "
            "Fall. Full body not visible, Falling (SW)[3.4 to 6]; Sitting[0 to 3.4]"
        )
        self.assertEqual([(i.name, i.start, i.end) for i in a],
                         [("Falling", 3.4, 6.0), ("Sitting", 0.0, 3.4)])
        b = ft.parse_classes("x, Walking to falling, Falling (SW)[1.8 to 5]:; Walking[0 to 1.8]")
        self.assertEqual(b[0].start, 1.8)
        c = ft.parse_classes("y, Reading[6 to 10]; Sitting[3 to 10]; Walking[1 to 3]")
        self.assertEqual([i.name for i in c], ["Reading", "Sitting", "Walking"])

    def test_manifest(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "Subject 1", "Fall"))
            os.makedirs(os.path.join(root, "Subject 1", "ADL"))
            for kind, n in (("Fall", "01.mp4"), ("ADL", "01.mp4")):
                open(os.path.join(root, "Subject 1", kind, n), "wb").close()
            with open(os.path.join(root, "Subject 1", "Fall.csv"), "w") as f:
                f.write("File Name,Length,Time,Attire,Description, Classes\n")
                f.write("01.mp4,06, Day,Shirt, Fall, Falling (SW)[3.4 to 6]; Sitting[0 to 3.4]\n")
                f.write("99.mp4,06, Day,Shirt, missing file, Falling (SW)[1 to 6]\n")
            with open(os.path.join(root, "Subject 1", "ADL.csv"), "w") as f:
                f.write("File Name,Length,Time,Attire,Description, Classes\n")
                f.write("01.mp4,08, Day,Shirt, Sleep, Sitting[0 to 1]; Sleeping[2 to 8]\n")
            items = ft.load_manifest(root)
            self.assertEqual(sorted(i.key for i in items),
                             ["Subject 1/ADL/01.mp4", "Subject 1/Fall/01.mp4"])
            fall = next(i for i in items if i.kind == "Fall")
            self.assertEqual(fall.onset, 3.4)
            self.assertIsNone(next(i for i in items if i.kind == "ADL").onset)


class LabelTests(unittest.TestCase):
    def test_label_window(self):
        item = ft.VideoItem("v", "S", "Fall", [ft.Interval("Falling", 3.0, 6.0)])
        self.assertEqual(ft.label_window(2.9, item), 0)
        self.assertEqual(ft.label_window(3.2, item), -1)
        self.assertEqual(ft.label_window(3.5, item), 1)
        self.assertEqual(ft.label_window(5.0, item), 1)
        self.assertEqual(ft.label_window(5.5, item), 0)
        adl = ft.VideoItem("v", "S", "ADL", [])
        self.assertEqual(ft.label_window(4.0, adl), 0)


class FeatureTests(unittest.TestCase):
    def window(self, track, i0=40):
        grid = ff.make_grid(track["duration"])
        b, k, v = ff.resample_nearest(track["ts"], track["bboxes"], track["kpts"], grid)
        s = slice(i0, i0 + ff.WINDOW_N)
        return b[s], k[s], v[s]

    def test_shape_and_validity(self):
        b, k, v = self.window(synth_track("walk"))
        f = ff.window_features(b, k, v)
        self.assertEqual(f.shape, (ff.WINDOW_N, ff.FEATURE_DIM))
        self.assertTrue(v.all())
        self.assertTrue(np.isfinite(f).all())

    def test_translation_and_scale_invariance(self):
        t1 = synth_track("fall", scale=180.0)
        t2 = synth_track("fall", scale=90.0)
        t2["bboxes"] = t2["bboxes"] + np.array([50, 30, 50, 30], dtype=np.float32)
        t2["kpts"] = t2["kpts"].copy()
        t2["kpts"][:, :, :2] += np.array([50, 30], dtype=np.float32)
        f1 = ff.window_features(*self.window(t1, 50))
        f2 = ff.window_features(*self.window(t2, 50))
        self.assertLess(float(np.abs(f1 - f2).mean()), 0.05)

    def test_missing_keypoints_are_zeroed(self):
        t = synth_track("walk")
        t["kpts"][:, 9:11, 2] = 0.1  # wrists unseen
        f = ff.window_features(*self.window(t))
        self.assertTrue((f[:, 9 * 3 : 11 * 3] == 0).all())

    def test_gap_marks_invalid(self):
        grid = ff.make_grid(2.0)
        ts = np.array([0.0, 0.1, 1.5])
        boxes = np.tile(np.array([0, 0, 10, 20], dtype=np.float32), (3, 1))
        kp = np.zeros((3, 17, 3), dtype=np.float32)
        _, _, valid = ff.resample_nearest(ts, boxes, kp, grid)
        self.assertTrue(valid[0] and valid[1])
        self.assertFalse(valid[7])  # no frame within 0.1 s of t=0.7
        self.assertTrue(valid[15])

    def test_flip_swaps_sides(self):
        t = synth_track("walk")
        b, k = ff.flip_horizontal(t["bboxes"], t["kpts"], 640.0)
        self.assertTrue((b[:, 0] < b[:, 2]).all())
        # left shoulder of the original becomes the right shoulder, mirrored
        self.assertAlmostEqual(float(k[0, 6, 0]), 640.0 - float(t["kpts"][0, 5, 0]), places=3)


class PipelineTests(unittest.TestCase):
    def make_corpus(self):
        items, tracks = [], {}
        for s in range(3):
            subject = f"Subject {s + 1}"
            for n in range(4):
                onset = 1.5 + 0.3 * n
                it = ft.VideoItem(f"{subject}/F{n}", subject, "Fall",
                                  [ft.Interval("Falling", onset, 7.0)])
                it.path = f"{subject}/Fall/{n}.mp4"
                items.append(it)
                tracks[it.key] = synth_track("fall", onset=onset, seed=s * 10 + n)
            for n, kind in enumerate(("walk", "sleep", "walk")):
                it = ft.VideoItem(f"{subject}/A{n}", subject, "ADL", [])
                it.path = f"{subject}/ADL/{n}.mp4"
                items.append(it)
                tracks[it.key] = synth_track(kind, onset=2.0, seed=100 + s * 10 + n)
        return items, tracks

    def test_dataset_train_and_evaluate(self):
        items, tracks = self.make_corpus()
        data = ft.build_dataset(items, tracks)
        self.assertEqual(data["X"].shape[1:], (ff.WINDOW_N, ff.FEATURE_DIM))
        self.assertGreater(data["y"].sum(), 10)
        self.assertGreater((data["y"] == 0).sum(), data["y"].sum())

        train = data["subject"] != "Subject 3"
        model = ft.train_model(data["X"][train], data["y"][train], epochs=15)
        test_items = [i for i in items if i.subject == "Subject 3"]
        test = data["subject"] == "Subject 3"
        probs = ft.predict_proba(model, data["X"][test])
        sub = {k: v[test] for k, v in data.items()}
        stats = ft.evaluate_probs(test_items, tracks, sub, probs, 0.5)
        self.assertEqual(stats.falls, 4)
        self.assertGreaterEqual(stats.detected, 3)  # plumbing + clear synthetic signal
        self.assertLessEqual(stats.false_alarms, 1)

    def test_heuristic_baseline_runs(self):
        items, tracks = self.make_corpus()
        stats = ft.evaluate_heuristic(items, tracks)
        self.assertEqual(stats.falls, 12)
        self.assertGreater(stats.detected, 0)

    def test_pick_threshold_and_model_roundtrip(self):
        from fall_model import load_model, save_model

        items, tracks = self.make_corpus()
        data = ft.build_dataset(items, tracks)
        model = ft.train_model(data["X"], data["y"], epochs=5)
        probs = ft.predict_proba(model, data["X"])
        thr, _ = ft.pick_threshold(items, tracks, data, probs)
        self.assertTrue(0.3 <= thr <= 0.99)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "m.pt")
            save_model(model, path, thr)
            loaded = load_model(path)
            again = ft.predict_proba(loaded["model"], data["X"][:5])
            self.assertTrue(np.allclose(again, probs[:5], atol=1e-5))
            self.assertAlmostEqual(loaded["threshold"], thr, places=6)


if __name__ == "__main__":
    unittest.main()
