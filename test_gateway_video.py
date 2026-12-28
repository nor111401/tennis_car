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

    def test_selects_imx708_before_other_cameras_and_skips_empty_constructor(self):
        from camera_profile import open_csi_camera
        from unittest.mock import Mock

        camera = Mock()
        with patch.dict("sys.modules", {"picamera2": types.SimpleNamespace(Picamera2=camera)}):
            camera.global_camera_info.return_value = []
            with self.assertRaisesRegex(RuntimeError, "CSI"):
                open_csi_camera()
            camera.assert_not_called()
            camera.global_camera_info.return_value = [
                {"Model": "imx219", "Id": "/base/imx219@10", "Num": 1},
                {"Model": "imx708_wide", "Id": "/base/imx708@1a", "Num": 0},
            ]
            self.assertIs(open_csi_camera(), camera.return_value)
            camera.assert_called_once_with(1)

    def test_full_frame_verifier_tracks_edges_and_preserves_pickup_alignment(self):
        from tennis_ball_rpi import (
            ColorOnlyRunner, FILTER_CONFIG, MultiBallTracker, TargetConfirmation,
            prepare_inference, process_bounding_boxes,
        )
        from zmotord_uart import MotorConfig, MotorController, Motion

        runner = ColorOnlyRunner(FILTER_CONFIG, Path(__file__).with_name("tennis_ball_verifier.npz"))
        for x, motion in ((40, Motion.TURN_LEFT), (320, Motion.FORWARD),
                          (380, Motion.TURN_RIGHT), (600, Motion.TURN_RIGHT)):
            with self.subTest(x=x):
                frame = np.zeros((360, 640, 3), dtype=np.uint8)
                cv2.circle(frame, (x, 300), 22, (210, 255, 40), -1)
                features, preview = prepare_inference(runner, frame)
                confirmation, tracker = TargetConfirmation(3, .2), MultiBallTracker()
                for _ in range(3):
                    _, position, area, steering, details = process_bounding_boxes(
                        runner.classify(features), preview, 1000, 1000, confirmation, tracker,
                        log_events=False,
                    )
                self.assertTrue(details["detected"])
                self.assertAlmostEqual(details["ball_x"], x / 640, delta=.01)
                self.assertAlmostEqual(area, np.pi * 22**2 / 360**2, delta=.001)
                controller = MotorController(MotorConfig(enabled=False))
                bottom = details["ball_y"] + details["ball_height"] / 2
                self.assertEqual(controller.update(position, area, steering, bottom), motion)
                self.assertEqual(controller.pickup_active, x == 320)

    def test_side_target_cannot_mask_close_color_in_driving_path(self):
        from tennis_ball_rpi import (
            ColorOnlyRunner, FILTER_CONFIG, MultiBallTracker, TargetConfirmation,
            process_bounding_boxes,
        )
        runner = ColorOnlyRunner(FILTER_CONFIG, Path(__file__).with_name("tennis_ball_verifier.npz"))
        frame = np.zeros((360, 640, 3), dtype=np.uint8)
        cv2.circle(frame, (600, 300), 22, (210, 255, 40), -1)
        result = runner.classify(frame)
        # Keep the verified edge candidate; the foreground is a large unboxed patch.
        color, _ = result["result"]["_candidate_masks"]
        color[:, 140:500] = 255
        frame[:, 140:500] = (210, 255, 40)
        _, _, area, _, details = process_bounding_boxes(
            result, frame, 1000, 1000, TargetConfirmation(3, .2), MultiBallTracker(),
            log_events=False,
        )
        self.assertEqual(details["vision_status"], "TOO_CLOSE")
        self.assertEqual(area, 1.0)

    def test_camera_worker_publishes_two_full_resolution_jpegs_after_timeout(self):
        import tennis_ball_rpi

        core = RobotGatewayCore()
        runtime = RobotRuntime(core, RuntimeSettings(camera_enabled=True, boot_mode=GatewayMode.PAUSED), Path(__file__).parent)
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        frame[:, :120] = (0, 0, 255)
        frame[:, 1000:] = (255, 0, 0)
        captured = []
        closed = []
        fail_capture = True

        class FakeCamera:
            @staticmethod
            def global_camera_info():
                return [{"Id": "/base/imx708@1a", "Model": "imx708"}]

            def __init__(self, index):
                assert index == 0

            camera_properties = {"Model": "imx708"}
            camera_controls = {}
            def create_video_configuration(self, **kwargs):
                return kwargs
            def configure(camera, config):
                self.assertEqual(config["sensor"]["output_size"], (2304, 1296))
                self.assertEqual(config["main"]["size"], (1280, 720))
            def start(self):
                pass
            def close(camera):
                closed.append(camera)
            def capture_array(camera, *, wait):
                self.assertEqual(wait, 2.0)
                if fail_capture:
                    raise TimeoutError
                captured.append(True)
                if len(captured) == 2:
                    runtime._stop_event.set()
                return frame.copy()

        class FakeRunner(tennis_ball_rpi.ColorOnlyRunner):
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
            self.assertEqual(preview.shape[:2], (720, 1280))
            return cv2.cvtColor(preview, cv2.COLOR_RGB2BGR), "RIGHT", .01, .7, details
        runtime.frames.publish(b"stale", 1.0)
        with patch.dict("sys.modules", {"picamera2": types.SimpleNamespace(Picamera2=FakeCamera)}), \
             patch.object(tennis_ball_rpi, "DIGITAL_ZOOM", 1), \
             patch.object(tennis_ball_rpi, "build_runner_context", return_value=nullcontext(FakeRunner(tennis_ball_rpi.FILTER_CONFIG))), \
             patch.object(tennis_ball_rpi, "process_bounding_boxes", side_effect=process), \
             patch("robot_gateway.runtime.time.sleep"), \
             patch("robot_gateway.runtime.time.perf_counter", side_effect=[99, 100, 101, 102]), \
             patch.object(runtime.frames, "publish", side_effect=lambda jpeg, stamp: published.append(jpeg)):
            core.state.mode = GatewayMode.AUTO
            runtime._camera_session()
            self.assertFalse(core.telemetry()["cameraOnline"])
            self.assertFalse(core.telemetry()["videoReady"])
            self.assertIn("no CSI frame", core.telemetry()["runtimeError"])
            self.assertEqual(core.telemetry()["mode"], "PAUSED")
            self.assertFalse(runtime._get_observation().valid)
            self.assertIsNone(runtime.frames.wait_after(0, 0))
            published.clear()
            fail_capture = False
            runtime._camera_session()
        self.assertEqual(len(closed), 2)
        self.assertIsNot(closed[0], closed[1])
        self.assertIsNone(core.telemetry()["runtimeError"])
        self.assertEqual(len(published), 2)
        for jpeg in published:
            decoded = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(decoded.shape[:2], (720, 1280))
            self.assertGreater(int(decoded[100, 10, 2]), 240)
            self.assertGreater(int(decoded[100, 1260, 0]), 240)
        observation = runtime._get_observation()
        self.assertEqual(observation.target_x, .7)
        self.assertAlmostEqual(observation.target_bottom, .85)
        self.assertEqual(observation.area_ratio, .01)
        self.assertEqual(core.telemetry()["mode"], "PAUSED")
        self.assertEqual(core.telemetry()["videoInferenceRegion"], {"x": 0, "y": 0, "width": 1, "height": 1})


if __name__ == "__main__":
    unittest.main()
