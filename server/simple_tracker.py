"""Tiny IoU tracker: gives each detected person a stable id across frames.

Avoids the `lap` dependency that ultralytics' built-in ByteTrack needs.
Good enough for a demo with a few people; not for crowded scenes.
"""

from __future__ import annotations

from typing import Dict, List, Sequence, Tuple

Box = Tuple[float, float, float, float]


def iou(a: Box, b: Box) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0:
        return 0.0
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    return inter / (area_a + area_b - inter)


class SimpleTracker:
    def __init__(self, min_iou: float = 0.2, max_missed: int = 15) -> None:
        self.min_iou = min_iou
        self.max_missed = max_missed
        self._next_id = 1
        self._tracks: Dict[int, Box] = {}
        self._missed: Dict[int, int] = {}

    def update(self, boxes: Sequence[Box]) -> List[int]:
        """Return one track id per input box (same order)."""
        pairs = sorted(
            (
                (iou(tb, box), tid, i)
                for tid, tb in self._tracks.items()
                for i, box in enumerate(boxes)
            ),
            reverse=True,
        )
        ids: List[int] = [-1] * len(boxes)
        used_tracks: set = set()
        for score, tid, i in pairs:
            if score < self.min_iou:
                break
            if ids[i] != -1 or tid in used_tracks:
                continue
            ids[i] = tid
            used_tracks.add(tid)

        for i, box in enumerate(boxes):
            if ids[i] == -1:
                ids[i] = self._next_id
                self._next_id += 1
            self._tracks[ids[i]] = box
            self._missed[ids[i]] = 0

        for tid in list(self._tracks):
            if tid not in ids:
                self._missed[tid] = self._missed.get(tid, 0) + 1
                if self._missed[tid] > self.max_missed:
                    del self._tracks[tid]
                    del self._missed[tid]
        return ids
