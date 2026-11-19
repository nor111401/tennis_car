"""Video geometry regression without real camera, UART or GPIO access."""

from contextlib import nullcontext
from pathlib import Path
import types
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from robot_gateway.core import GatewayMode, RobotGatewayCore
from robot_gateway.runtime import RobotRuntime, RuntimeSettings
from robot_gateway.video_geometry import camera_video_layout, compose_camera_video


class CameraVideoTests(unittest.TestCase):
    def test_landscape_full_frame_and_inference_region(self):
        layout = camera_video_layout(960, 720)
        self.assertEqual((layout["width"], layout["height"]), (640, 480))
        self.assertEqual(layout["region"], {"x": .125, "y": 0, "width": .75, "height": 1})
        full = np.zeros((720, 960, 3), dtype=np.uint8)
        full[:, :120] = (255, 0, 0)
        full[:, 840:] = (0, 0, 255)
        square = np.full((640, 640, 3), (0, 255, 0), dtype=np.uint8)
        full_before, square_before = full.copy(), square.copy()
        display = compose_camera_video(full, square, cv2, layout)
        self.assertEqual(display.shape, (480, 640, 3))
        np.testing.assert_array_equal(display[100, 10], (0, 0, 255))
        np.testing.assert_array_equal(display[100, 630], (255, 0, 0))
        np.testing.assert_array_equal(display[100, 320], (0, 255, 0))
        np.testing.assert_array_equal(full, full_before)
        np.testing.assert_array_equal(square, square_before)

    def test_portrait_square_zoom_and_small_frame_layouts(self):
        self.assertEqual(camera_video_layout(720, 960)["region"],
                         {"x": 0, "y": .125, "width": 1, "height": .75})
        self.assertEqual(camera_video_layout(720, 720)["region"],
                         {"x": 0, "y": 0, "width": 1, "height": 1})
        self.assertEqual(camera_video_layout(320, 240)["width"], 320)
        # Digital zoom can produce odd dimensions; the square must still fit.
        layout = camera_video_layout(641, 481)
        self.assertLessEqual(layout["left"] + layout["side"], layout["width"])
        self.assertLessEqual(layout["top"] + layout["side"], layout["height"])
        for width, height in ((0, 720), (960, 0)):
            with self.assertRaises(ValueError):
                camera_video_layout(width, height)

    def test_telemetry_keeps_square_control_coordinates_and_copies_region(self):
        core = RobotGatewayCore()
        region = camera_video_layout(960, 720)["region"]
        arguments = dict(detected=True, confidence=.9, ball_x=.7, ball_y=.8,
                         ball_width=.1, ball_height=.2, camera_fps=15, inference_ms=20)
        core.update_perception(**arguments, video_inference_region=region)
        region["x"] = 0
        telemetry = core.telemetry()
        self.assertEqual(telemetry["videoInferenceRegion"]["x"], .125)
        self.assertEqual((telemetry["ballX"], telemetry["ballY"]), (.7, .8))
        telemetry["videoInferenceRegion"]["x"] = 0
        self.assertEqual(core.telemetry()["videoInferenceRegion"]["x"], .125)
        core.update_perception(**arguments)
        self.assertIsNone(core.telemetry()["videoInferenceRegion"])

    def test_camera_worker_publishes_two_rectangular_jpegs_with_square_observation(self):
        import tennis_ball_rpi

        core = RobotGatewayCore()
        runtime = RobotRuntime(core, RuntimeSettings(camera_enabled=True, boot_mode=GatewayMode.PAUSED), Path(__file__).parent)
        frame = np.zeros((720, 960, 3), dtype=np.uint8)
        frame[:, :120] = (0, 0, 255)
        frame[:, 840:] = (255, 0, 0)
        captured = []

        class FakeCamera:
            def create_video_configuration(self, **kwargs):
                return kwargs
            def configure(self, config):
                pass
            def start(self):
                pass
            def stop(self):
                pass
            def capture_array(self):
                captured.append(True)
                if len(captured) == 2:
                    runtime._stop_event.set()
                return frame.copy()

        class FakeRunner:
            def init(self):
                return {"model_parameters": {"image_input_width": 96, "image_input_height": 96}}
            def get_features_from_image(self, image):
                return image, None
            def classify(self, features):
                return {"result": {"bounding_boxes": []}}

        details = {"detected": True, "confidence": .9, "ball_x": .7, "ball_y": .8,
                   "ball_width": .1, "ball_height": .1, "bottom_exit_loss": False}
        published = []
        def process(result, preview, *args, **kwargs):
            self.assertEqual(preview.shape[:2], (720, 720))
            return np.zeros((640, 640, 3), dtype=np.uint8), "RIGHT", .01, .7, details
        with patch.dict("sys.modules", {"picamera2": types.SimpleNamespace(Picamera2=FakeCamera)}), \
             patch.object(tennis_ball_rpi, "DIGITAL_ZOOM", 1), \
             patch.object(tennis_ball_rpi, "build_runner_context", return_value=nullcontext(FakeRunner())), \
             patch.object(tennis_ball_rpi, "process_bounding_boxes", side_effect=process), \
             patch("robot_gateway.runtime.time.sleep"), \
             patch("robot_gateway.runtime.time.perf_counter", side_effect=[100, 101, 102]), \
             patch.object(runtime.frames, "publish", side_effect=lambda jpeg, stamp: published.append(jpeg)):
            runtime._vision_loop()
        self.assertIsNone(core.telemetry()["runtimeError"])
        self.assertEqual(len(published), 2)
        for jpeg in published:
            decoded = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(decoded.shape[:2], (480, 640))
            self.assertGreater(int(decoded[100, 10, 2]), 240)
            self.assertGreater(int(decoded[100, 630, 0]), 240)
        observation = runtime._get_observation()
        self.assertEqual(observation.target_x, .7)
        self.assertAlmostEqual(observation.target_bottom, .85)
        self.assertEqual(observation.area_ratio, .01)
        self.assertEqual(core.telemetry()["mode"], "PAUSED")
        self.assertEqual(core.telemetry()["videoInferenceRegion"]["width"], .75)


if __name__ == "__main__":
    unittest.main()
