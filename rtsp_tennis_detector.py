"""Full-frame adapter for the existing tennis model, independent of robot control."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import time

import cv2
import numpy as np

from tennis_ball_verifier import TennisBallVerifier, expanded_crop
from tennis_candidate_filter import (
    CandidateFilterConfig,
    build_candidate_masks,
    evaluate_candidate,
    find_color_candidate_boxes,
    resolve_verified_circle_splits,
)


DEFAULT_MODEL = Path(__file__).with_name("tennis_ball_verifier.npz")


@dataclass(frozen=True)
class BallDetection:
    """Box coordinates normalized to the complete source frame, not a crop."""

    x: float
    y: float
    width: float
    height: float
    confidence: float


@dataclass(frozen=True)
class DetectionResult:
    balls: tuple[BallDetection, ...]
    inference_ms: float
    input_size: tuple[int, int]
    warning: str = ""
    model_name: str = "原轻量网球模型"
    device: str = "CPU"


def _box_iou(left: BallDetection, right: BallDetection) -> float:
    width = max(0.0, min(left.x + left.width, right.x + right.width) - max(left.x, right.x))
    height = max(0.0, min(left.y + left.height, right.y + right.height) - max(left.y, right.y))
    intersection = width * height
    union = left.width * left.height + right.width * right.height - intersection
    return intersection / union if union > 0 else 0.0


class TennisDetector:
    def __init__(
        self, model_path: Path = DEFAULT_MODEL, max_side: int = 1280,
        min_area: float | None = None,
    ):
        if max_side < 320:
            raise ValueError("Detection max_side must be at least 320")
        self.verifier = TennisBallVerifier(model_path)
        self.config = CandidateFilterConfig(confidence_threshold=self.verifier.threshold)
        if min_area is not None:
            if not 0 < min_area <= 1:
                raise ValueError("min_area must be in (0, 1]")
            self.config = replace(self.config, object_area_min=min_area)
        self.config.validate()
        self.max_side = max_side

    def detect(self, frame_bgr: np.ndarray) -> DetectionResult:
        started = time.perf_counter()
        height, width = frame_bgr.shape[:2]
        ratio = min(1.0, self.max_side / max(width, height))
        if ratio < 1:
            image_bgr = cv2.resize(
                frame_bgr, (max(1, round(width * ratio)), max(1, round(height * ratio))),
                interpolation=cv2.INTER_AREA,
            )
        else:
            image_bgr = frame_bgr
        # Keep all four edges of rectangular RTSP frames. The Raspberry Pi
        # runner's center-square crop would discard much of this camera's view.
        image_rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
        image_height, image_width = image_rgb.shape[:2]
        color_mask, highlight_mask = build_candidate_masks(image_rgb, self.config)
        coordinate_size = 1000
        boxes = find_color_candidate_boxes(
            image_rgb, self.config, coordinate_size,
            color_mask=color_mask, highlight_mask=highlight_mask,
        )
        accepted = []
        for box in boxes:
            patch = expanded_crop(image_rgb, (
                box["x"] * image_width / coordinate_size,
                box["y"] * image_height / coordinate_size,
                box["width"] * image_width / coordinate_size,
                box["height"] * image_height / coordinate_size,
            ))
            box["value"] = self.verifier.predict_probability(patch)
            if box.get("highlight_candidate"):
                box["glare_candidate"] = True
            else:
                box["trained_verifier"] = True
            metrics = evaluate_candidate(
                image_rgb, box, coordinate_size, coordinate_size, self.config,
                color_mask=color_mask, highlight_mask=highlight_mask,
            )
            if metrics.accepted:
                accepted.append((box, metrics))

        candidates = []
        for box, metrics in resolve_verified_circle_splits(accepted):
            # Use the accepted current-frame contour instead of the expanded
            # model crop, so the drawn box doesn't include background padding.
            x, y, box_width, box_height = cv2.boundingRect(metrics.object_contour)
            x1, y1 = max(0, x) / image_width, max(0, y) / image_height
            x2 = min(image_width, x + box_width) / image_width
            y2 = min(image_height, y + box_height) / image_height
            candidates.append(BallDetection(x1, y1, x2 - x1, y2 - y1, float(box["value"])))
        # Remove color/glare boxes of the same ball after model validation.
        # Distinct touching/split balls have lower overlap and remain separate.
        balls = []
        for ball in sorted(candidates, key=lambda item: item.confidence, reverse=True):
            if not any(_box_iou(ball, other) > 0.65 for other in balls):
                balls.append(ball)

        sample = image_rgb[::8, ::8]
        colored_fraction = float(np.mean(np.ptp(sample, axis=2) > 20))
        warning = (
            "画面接近黑白，颜色模型可能漏检"
            if colored_fraction < 0.005 and not balls else ""
        )
        return DetectionResult(
            balls=tuple(balls), inference_ms=(time.perf_counter() - started) * 1000,
            input_size=(image_width, image_height), warning=warning,
        )
