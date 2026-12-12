"""Frame differencing engine using OpenCV and NumPy."""

from __future__ import annotations

import hashlib
from typing import Union

import cv2
import numpy as np
from PIL import Image

from shared_contracts import BoundingBox

FrameInput = Union[np.ndarray, Image.Image]


def to_rgb_array(frame: FrameInput) -> np.ndarray:
    """Convert a PIL Image or NumPy array (RGB/RGBA/Grayscale) into an RGB uint8 array."""
    if isinstance(frame, Image.Image):
        if frame.mode != "RGB":
            frame = frame.convert("RGB")
        return np.asarray(frame, dtype=np.uint8)

    if isinstance(frame, np.ndarray):
        arr = frame
        if arr.dtype != np.uint8:
            arr = np.clip(arr, 0, 255).astype(np.uint8)
        if arr.ndim == 2:
            return cv2.cvtColor(arr, cv2.COLOR_GRAY2RGB)
        if arr.ndim == 3:
            if arr.shape[2] == 4:
                return arr[:, :, :3]
            if arr.shape[2] == 3:
                return arr
        raise ValueError(f"Unsupported ndarray shape for frame: {arr.shape}")

    raise TypeError(f"Unsupported frame type: {type(frame)!r}")


class FrameDiffer:
    """Detects changed rectangular regions between consecutive RGB/RGBA frames."""

    def __init__(
        self,
        diff_threshold: int = 18,
        min_area: int = 100,
        padding: int = 6,
        merge_distance: int = 12,
    ) -> None:
        self.diff_threshold = diff_threshold
        self.min_area = min_area
        self.padding = padding
        self.merge_distance = merge_distance

    @staticmethod
    def compute_hash(frame: FrameInput) -> str:
        """Return a deterministic short SHA-256 hash of the RGB frame pixels."""
        arr = to_rgb_array(frame)
        return hashlib.sha256(arr.tobytes()).hexdigest()[:16]

    @staticmethod
    def merge_boxes(boxes: list[BoundingBox], max_gap: int = 0) -> list[BoundingBox]:
        """Merge overlapping or nearby bounding boxes within `max_gap` pixels."""
        if not boxes:
            return []

        rects = [[b.x, b.y, b.x + b.width, b.y + b.height] for b in boxes]
        changed = True
        while changed:
            changed = False
            merged: list[list[int]] = []
            while rects:
                curr = rects.pop(0)
                idx = 0
                while idx < len(rects):
                    other = rects[idx]
                    if (
                        curr[0] - max_gap <= other[2]
                        and curr[2] + max_gap >= other[0]
                        and curr[1] - max_gap <= other[3]
                        and curr[3] + max_gap >= other[1]
                    ):
                        curr = [
                            min(curr[0], other[0]),
                            min(curr[1], other[1]),
                            max(curr[2], other[2]),
                            max(curr[3], other[3]),
                        ]
                        rects.pop(idx)
                        changed = True
                    else:
                        idx += 1
                merged.append(curr)
            rects = merged

        result = [
            BoundingBox(x=r[0], y=r[1], width=r[2] - r[0], height=r[3] - r[1])
            for r in rects
        ]
        result.sort(key=lambda b: (b.y, b.x))
        return result

    def diff(
        self, prev_frame: FrameInput | None, curr_frame: FrameInput
    ) -> tuple[list[BoundingBox], str]:
        """Compare `prev_frame` and `curr_frame` and return `(changed_regions, frame_hash)`.

        If `prev_frame` is None or has different dimensions, returns the full frame as a single
        changed region. If frames are identical, returns an empty list of regions.
        """
        curr_arr = to_rgb_array(curr_frame)
        img_h, img_w = curr_arr.shape[:2]
        frame_hash = hashlib.sha256(curr_arr.tobytes()).hexdigest()[:16]

        if prev_frame is None:
            return [BoundingBox(x=0, y=0, width=img_w, height=img_h)], frame_hash

        prev_arr = to_rgb_array(prev_frame)
        if prev_arr.shape != curr_arr.shape:
            return [BoundingBox(x=0, y=0, width=img_w, height=img_h)], frame_hash

        abs_diff = cv2.absdiff(prev_arr, curr_arr)
        channel_max = np.max(abs_diff, axis=2)
        _, mask = cv2.threshold(
            channel_max, self.diff_threshold, 255, cv2.THRESH_BINARY
        )

        if not np.any(mask):
            return [], frame_hash

        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
        closed_mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

        contours, _ = cv2.findContours(
            closed_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )

        raw_boxes: list[BoundingBox] = []
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            if w * h < self.min_area:
                continue
            px = max(0, x - self.padding)
            py = max(0, y - self.padding)
            px2 = min(img_w, x + w + self.padding)
            py2 = min(img_h, y + h + self.padding)
            raw_boxes.append(
                BoundingBox(x=px, y=py, width=px2 - px, height=py2 - py)
            )

        merged = self.merge_boxes(raw_boxes, max_gap=self.merge_distance)
        return merged, frame_hash
