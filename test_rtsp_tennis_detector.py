from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from rtsp_tennis_camera import DetectionStream, StreamSnapshot, parse_args
from rtsp_tennis_detector import BallDetection, DetectionResult, TennisDetector


def color_balls():
    frame = np.zeros((360, 640, 3), dtype=np.uint8)
    for x in (40, 600):
        cv2.circle(frame, (x, 220), 22, (40, 255, 210), -1)
    return frame


class DetectorAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.detector = TennisDetector(max_side=640)

    def test_complete_rectangular_view_and_bgr_conversion(self):
        frame = color_balls()
        original = frame.copy()
        result = self.detector.detect(frame)
        self.assertEqual(len(result.balls), 2)
        self.assertEqual(result.input_size, (640, 360))
        centers = sorted(ball.x + ball.width / 2 for ball in result.balls)
        self.assertAlmostEqual(centers[0], 40 / 640, delta=0.01)
        self.assertAlmostEqual(centers[1], 600 / 640, delta=0.01)
        self.assertTrue(all(ball.confidence >= 0.70 for ball in result.balls))
        np.testing.assert_array_equal(frame, original)

    def test_resizing_preserves_full_view_and_normalized_geometry(self):
        frame = cv2.resize(color_balls(), (1280, 720))
        result = self.detector.detect(frame)
        self.assertEqual(result.input_size, (640, 360))
        self.assertEqual(len(result.balls), 2)
        for ball in result.balls:
            self.assertGreaterEqual(ball.x, 0)
            self.assertGreaterEqual(ball.y, 0)
            self.assertLessEqual(ball.x + ball.width, 1)
            self.assertLessEqual(ball.y + ball.height, 1)

    def test_current_blank_frame_clears_previous_detections(self):
        self.assertEqual(len(self.detector.detect(color_balls()).balls), 2)
        result = self.detector.detect(np.zeros((360, 640, 3), dtype=np.uint8))
        self.assertEqual(result.balls, ())
        self.assertIn("黑白", result.warning)

    def test_real_model_threshold_cannot_fall_back_to_color_only(self):
        with patch.object(self.detector.verifier, "predict_probability", return_value=0.69):
            self.assertEqual(self.detector.detect(color_balls()).balls, ())

    def test_missing_model_fails_explicitly(self):
        with self.assertRaises(FileNotFoundError):
            TennisDetector(Path(__file__).with_name("missing_preview_test_model.npz"))

    def test_invalid_min_area_and_yolo_default(self):
        with self.assertRaises(ValueError):
            TennisDetector(min_area=0)
        self.assertEqual(parse_args([]).detector, "rjtpp")
        self.assertEqual(parse_args(["--detector", "legacy"]).detector, "legacy")


class FakeSource:
    profile = "low-latency"

    def __init__(self):
        self.lock = threading.Lock()
        self.latest = self.frame(1)
        self.stopped = False

    @staticmethod
    def frame(sequence, reconnects=0):
        return StreamSnapshot(
            frame=np.full((20, 30, 3), sequence, dtype=np.uint8),
            sequence=sequence, reconnects=reconnects, received_at=time.monotonic(),
            state="实时画面",
        )

    def set(self, sample):
        with self.lock:
            self.latest = sample

    def snapshot(self):
        with self.lock:
            return replace(self.latest)

    def start(self):
        pass

    def stop(self):
        self.stopped = True

    def join(self, timeout=None):
        pass

    def reconnect(self):
        self.set(self.frame(self.latest.sequence + 1, self.latest.reconnects + 1))


class ControlledDetector:
    model_name = "test tennis model"
    device = "test CPU"
    def __init__(self):
        self.entered = [threading.Event(), threading.Event()]
        self.release = [threading.Event(), threading.Event()]
        self.inputs = []

    def detect(self, frame):
        value = int(frame[0, 0, 0])
        index = len(self.inputs)
        self.inputs.append(value)
        if index < 2:
            self.entered[index].set()
            self.release[index].wait(2)
        return DetectionResult(
            (BallDetection(value / 10, 0.1, 0.1, 0.1, 0.99),), 1.0, (30, 20),
        )


class DetectionStreamTests(unittest.TestCase):
    def wait_for(self, predicate):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.005)
        self.fail("Timed out waiting for detector worker")

    def setUp(self):
        self.source = FakeSource()
        self.detector = ControlledDetector()
        self.stream = DetectionStream(self.source, self.detector)

    def tearDown(self):
        self.stream.stop()
        for release in self.detector.release:
            release.set()
        if self.stream.ident is not None:
            self.stream.join(2)
            self.assertFalse(self.stream.is_alive())
        self.assertTrue(self.source.stopped)

    def test_boxes_stay_with_original_frame_and_busy_worker_skips_old_inputs(self):
        self.stream.start()
        self.assertTrue(self.detector.entered[0].wait(2))
        self.source.set(self.source.frame(2))
        self.source.set(self.source.frame(3))
        self.detector.release[0].set()
        self.assertTrue(self.detector.entered[1].wait(2))
        result = self.stream.snapshot()
        self.assertEqual(result.sequence, 1)
        self.assertEqual(int(result.frame[0, 0, 0]), 1)
        self.assertAlmostEqual(result.detections[0].x, 0.1)
        self.assertEqual(self.detector.inputs[:2], [1, 3])

    def test_reconnected_source_cannot_use_old_result_or_old_boxes(self):
        self.stream.start()
        self.assertTrue(self.detector.entered[0].wait(2))
        self.detector.release[0].set()
        self.wait_for(lambda: self.stream.snapshot().sequence == 1 and self.stream.snapshot().frame is not None)
        self.source.set(self.source.frame(2, reconnects=1))
        self.assertTrue(self.detector.entered[1].wait(2))
        waiting = self.stream.snapshot()
        self.assertEqual(waiting.state, "正在检测")
        self.assertIsNone(waiting.frame)
        self.assertEqual(waiting.detections, ())
        self.detector.release[1].set()
        self.wait_for(lambda: self.stream.snapshot().sequence == 2 and self.stream.snapshot().frame is not None)
        self.assertEqual(self.stream.snapshot().reconnects, 1)

    def test_disconnected_source_hides_detections(self):
        self.stream.start()
        self.detector.release[0].set()
        self.wait_for(lambda: bool(self.stream.snapshot().detections))
        self.source.set(replace(self.source.snapshot(), state="连接中断"))
        result = self.stream.snapshot()
        self.assertEqual(result.state, "连接中断")
        self.assertEqual(result.detections, ())
        self.assertEqual(result.detector_name, "test tennis model")
        self.assertEqual(result.inference_device, "test CPU")

    def test_inference_error_is_visible_and_never_reuses_previous_boxes(self):
        self.detector.release[0].set()
        with patch.object(self.detector, "detect", side_effect=ValueError("bad model")):
            self.stream.start()
            self.wait_for(lambda: self.stream.snapshot().state == "检测失败")
        result = self.stream.snapshot()
        self.assertEqual(result.detections, ())
        self.assertIn("ValueError", result.detail)


if __name__ == "__main__":
    unittest.main()
