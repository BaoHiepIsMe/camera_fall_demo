"""Heuristic fall detector working on YOLO-pose (COCO-17) keypoints.

Pure Python: no ultralytics / OpenCV import, so it can be unit tested with
synthetic keypoints. This is a DEMO heuristic, not a trained fall model.

Idea per tracked person:
  1. Classify each frame as upright / lying from the torso angle
     (shoulder-mid -> hip-mid vs. vertical), with the bbox aspect ratio as
     fallback when keypoints are missing.
  2. A fall candidate starts when the person goes from upright to lying FAST
     (<= max_transition_s) and the hips dropped by >= min_drop_ratio of the
     person's standing height. Slowly lying down (sofa, bed) is not a fall.
  3. The candidate is confirmed only if the person stays lying for confirm_s.
     Getting up before that cancels it.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Optional, Sequence, Tuple

L_SHOULDER, R_SHOULDER, L_HIP, R_HIP = 5, 6, 11, 12

Keypoint = Tuple[float, float, float]  # x, y, confidence


@dataclass(frozen=True)
class FallConfig:
    kpt_conf: float = 0.3
    upright_angle_deg: float = 35.0
    lying_angle_deg: float = 55.0
    upright_aspect: float = 0.9  # bbox w/h, used when torso is unknown
    lying_aspect: float = 1.2
    min_torso_ratio: float = 0.25  # torso length / max(bbox w, h) to trust angle
    min_drop_ratio: float = 0.25  # hip drop / standing height
    max_transition_s: float = 1.0
    confirm_s: float = 2.0
    cancel_grace_s: float = 1.0
    recover_s: float = 1.0
    cooldown_s: float = 30.0
    drop_window_s: float = 2.0  # look back this far for the standing hip height
    track_timeout_s: float = 3.0


class FallState(str, Enum):
    NORMAL = "normal"
    CANDIDATE = "candidate"  # fast drop seen, waiting to see if they stay down
    ALERTED = "alerted"


@dataclass(frozen=True)
class Detection:
    track_id: int
    bbox: Tuple[float, float, float, float]  # x1, y1, x2, y2
    keypoints: Sequence[Keypoint]  # 17 COCO keypoints


@dataclass(frozen=True)
class FallEvent:
    track_id: int
    time: float
    torso_angle: Optional[float]
    drop_ratio: float
    transition_s: float


@dataclass(frozen=True)
class Posture:
    torso_angle: Optional[float]
    aspect: float
    center_y: float
    height: float
    upright: bool
    lying: bool


def _mean_point(points: List[Keypoint]) -> Optional[Tuple[float, float]]:
    if not points:
        return None
    return (
        sum(p[0] for p in points) / len(points),
        sum(p[1] for p in points) / len(points),
    )


def analyze(det: Detection, cfg: FallConfig) -> Posture:
    x1, y1, x2, y2 = det.bbox
    w = max(x2 - x1, 1e-6)
    h = max(y2 - y1, 1e-6)
    aspect = w / h

    def good(idx: int) -> Optional[Keypoint]:
        if idx >= len(det.keypoints):
            return None
        kp = det.keypoints[idx]
        return kp if kp[2] >= cfg.kpt_conf else None

    shoulders = [k for k in (good(L_SHOULDER), good(R_SHOULDER)) if k]
    hips = [k for k in (good(L_HIP), good(R_HIP)) if k]
    shoulder_mid = _mean_point(shoulders)
    hip_mid = _mean_point(hips)

    angle: Optional[float] = None
    if shoulder_mid and hip_mid:
        dx = hip_mid[0] - shoulder_mid[0]
        dy = hip_mid[1] - shoulder_mid[1]
        torso_len = math.hypot(dx, dy)
        if torso_len >= cfg.min_torso_ratio * max(w, h):
            angle = math.degrees(math.atan2(abs(dx), abs(dy)))

    center_y = hip_mid[1] if hip_mid else (y1 + y2) / 2

    if angle is not None:
        upright = angle <= cfg.upright_angle_deg
        lying = angle >= cfg.lying_angle_deg
    else:
        upright = aspect <= cfg.upright_aspect
        lying = aspect >= cfg.lying_aspect
    return Posture(angle, aspect, center_y, h, upright, lying)


class _Track:
    def __init__(self, cfg: FallConfig) -> None:
        self.cfg = cfg
        self.state = FallState.NORMAL
        self.last_seen = 0.0
        self.ref_height: Optional[float] = None
        self.last_upright_t: Optional[float] = None
        self.upright_cy: deque = deque()  # (t, hip y) of recent upright frames
        self.candidate_since: Optional[float] = None
        self.candidate_info: Optional[Tuple[Optional[float], float, float]] = None
        self.not_lying_since: Optional[float] = None
        self.upright_since: Optional[float] = None
        self.cooldown_until = 0.0

    def update(self, t: float, p: Posture, track_id: int) -> Optional[FallEvent]:
        cfg = self.cfg
        self.last_seen = t

        if p.upright:
            self.last_upright_t = t
            self.upright_cy.append((t, p.center_y))
            self.ref_height = (
                p.height
                if self.ref_height is None
                else 0.8 * self.ref_height + 0.2 * p.height
            )
            if self.upright_since is None:
                self.upright_since = t
        else:
            self.upright_since = None

        while self.upright_cy and t - self.upright_cy[0][0] > cfg.drop_window_s:
            self.upright_cy.popleft()

        if self.state == FallState.NORMAL:
            if (
                p.lying
                and t >= self.cooldown_until
                and self.last_upright_t is not None
                and self.upright_cy
                and self.ref_height
            ):
                transition = t - self.last_upright_t
                standing_cy = min(cy for _, cy in self.upright_cy)
                drop = (p.center_y - standing_cy) / self.ref_height
                if transition <= cfg.max_transition_s and drop >= cfg.min_drop_ratio:
                    self.state = FallState.CANDIDATE
                    self.candidate_since = t
                    self.candidate_info = (p.torso_angle, drop, transition)
                    self.not_lying_since = None
            return None

        if self.state == FallState.CANDIDATE:
            if p.upright:
                self._reset()
                return None
            if p.lying:
                self.not_lying_since = None
                assert self.candidate_since is not None
                if t - self.candidate_since >= cfg.confirm_s:
                    angle, drop, transition = self.candidate_info or (None, 0.0, 0.0)
                    self.state = FallState.ALERTED
                    self.cooldown_until = t + cfg.cooldown_s
                    return FallEvent(track_id, t, angle, drop, transition)
            else:
                if self.not_lying_since is None:
                    self.not_lying_since = t
                elif t - self.not_lying_since >= cfg.cancel_grace_s:
                    self._reset()
            return None

        # ALERTED: back to normal once the person stands for recover_s.
        if (
            self.upright_since is not None
            and t - self.upright_since >= cfg.recover_s
        ):
            self._reset()
        return None

    def _reset(self) -> None:
        self.state = FallState.NORMAL
        self.candidate_since = None
        self.candidate_info = None
        self.not_lying_since = None


class FallDetector:
    def __init__(self, config: Optional[FallConfig] = None) -> None:
        self.config = config or FallConfig()
        self._tracks: Dict[int, _Track] = {}

    def update(self, t: float, detections: Sequence[Detection]) -> List[FallEvent]:
        events: List[FallEvent] = []
        for det in detections:
            track = self._tracks.get(det.track_id)
            if track is None:
                track = _Track(self.config)
                self._tracks[det.track_id] = track
            ev = track.update(t, analyze(det, self.config), det.track_id)
            if ev:
                events.append(ev)
        stale = [
            tid
            for tid, tr in self._tracks.items()
            if t - tr.last_seen > self.config.track_timeout_s
        ]
        for tid in stale:
            del self._tracks[tid]
        return events

    def states(self) -> Dict[int, FallState]:
        return {tid: tr.state for tid, tr in self._tracks.items()}
