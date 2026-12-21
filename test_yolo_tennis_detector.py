from pathlib import Path
import contextlib
import io
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from yolo_tennis_detector import MODELS, Letterbox, YoloTennisDetector, decode_output, prepare_frame


class YoloGeometryTests(unittest.TestCase):
    def setUp(self):
        self.geometry = Letterbox(1920, 1080, 640, 640, 640, 360, 0, 140)

    def test_letterbox_keeps_edges_rgb_and_does_not_modify_source(self):
        frame = np.full((1080, 1920, 3), (10, 20, 240), dtype=np.uint8)
        frame[:, 0] = (255, 0, 0)
        original = frame.copy()
        tensor, geometry = prepare_frame(frame, (640, 640))
        self.assertEqual(geometry, self.geometry)
        self.assertEqual(tensor.shape, (1, 3, 640, 640))
        self.assertTrue(tensor.flags.c_contiguous)
        np.testing.assert_allclose(tensor[0, :, 200, 400], np.array([240, 20, 10]) / 255, atol=1e-6)
        np.testing.assert_allclose(tensor[0, :, 0, 0], 114 / 255, atol=1e-6)
        np.testing.assert_array_equal(frame, original)

    def test_xywh_score_and_overlapping_nms_map_to_full_rectangular_frame(self):
        raw = np.array([[[320, 321, 610], [320, 321, 400], [128, 128, 20],
                         [72, 72, 30], [.9, .8, .49]]], dtype=np.float32)
        balls = decode_output(raw, self.geometry, .5)
        self.assertEqual(len(balls), 1)
        ball = balls[0]
        np.testing.assert_allclose([ball.x, ball.y, ball.width, ball.height, ball.confidence],
                                   [.4, .4, .2, .2, .9], atol=1e-6)

    def test_1280_letterbox_and_boxes_map_back_to_same_full_frame(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        tensor, geometry = prepare_frame(frame, (1280, 1280))
        self.assertEqual(tensor.shape, (1, 3, 1280, 1280))
        self.assertEqual((geometry.resized_width, geometry.resized_height, geometry.top), (1280, 720, 280))
        raw = np.array([[[640, 640, 256, 144, .9], [640, 100, 20, 20, .99]]], np.float32)
        balls = decode_output(raw, geometry, .5)
        self.assertEqual(len(balls), 1)
        np.testing.assert_allclose([balls[0].x, balls[0].y, balls[0].width, balls[0].height],
                                   [.4, .4, .2, .2], atol=1e-6)

    def test_invalid_input_size_fails_before_loading_model(self):
        for size in (0, 319, 641, 2080, 640.0, True):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "Input size"):
                YoloTennisDetector(input_size=size)

    def test_padding_only_nan_negative_and_invalid_scores_are_rejected(self):
        rows = [[320, 20, 20, 20, .99], [320, 320, -10, 20, .9],
                [np.nan, 320, 10, 20, .9], [320, 320, 10, 20, 2]]
        self.assertEqual(decode_output(np.array(rows, np.float32).T[None], self.geometry, .5), ())

    def test_edge_boxes_clip_and_no_color_gate_is_used(self):
        raw = np.array([[[0, 320, 64, 72, .5], [640, 320, 64, 72, .6]]], np.float32)
        balls = decode_output(raw, self.geometry, .5)
        self.assertEqual(len(balls), 2)
        for b in balls:
            self.assertGreaterEqual(b.x, 0)
            self.assertLessEqual(b.x + b.width, 1)

    def test_odd_padding_uses_actual_rounded_dimensions(self):
        _, geometry = prepare_frame(np.zeros((333, 1000, 3), np.uint8), (640, 640))
        self.assertEqual(geometry.resized_height, 213)
        raw = np.array([[[320, geometry.top + 213 / 2, 640, 213, .9]]], np.float32)
        b = decode_output(raw, geometry, .5)[0]
        np.testing.assert_allclose([b.x, b.y, b.width, b.height], [0, 0, 1, 1])

    def test_end_to_end_xyxy_format_and_class_filter(self):
        raw = np.array([[[256, 284, 384, 356, .9, 0], [20, 200, 40, 220, .9, 1]]], np.float32)
        balls = decode_output(raw, self.geometry, .5, "end2end")
        self.assertEqual(len(balls), 1)
        self.assertAlmostEqual(balls[0].x, .4)

    def test_unknown_or_multiclass_output_and_empty_image_fail_explicitly(self):
        with self.assertRaises(ValueError):
            decode_output(np.zeros((1, 84, 8400)), self.geometry, .5)
        with self.assertRaises(ValueError):
            prepare_frame(np.zeros((0, 3, 3)), (640, 640))

    def test_missing_and_corrupted_pinned_models_fail_before_runtime(self):
        with self.assertRaises(FileNotFoundError):
            YoloTennisDetector(model_path=Path("does-not-exist.onnx"))
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / MODELS["rjtpp"]["file"]).write_bytes(b"corrupt graph")
            with patch("yolo_tennis_detector.MODEL_DIRECTORY", Path(directory)):
                with self.assertRaisesRegex(ValueError, "SHA256"):
                    YoloTennisDetector()


class LocalModelIntegrationTests(unittest.TestCase):
    """Run only when OpenVINO and the downloaded, ignored model are present."""
    def test_real_cpu_graph_black_frame_clears_boxes(self):
        try:
            import openvino  # noqa: F401
        except ImportError:
            self.skipTest("OpenVINO absent; use .venv-yolo")
        from yolo_tennis_detector import MODEL_DIRECTORY
        if not (MODEL_DIRECTORY / MODELS["rjtpp"]["file"]).is_file():
            self.skipTest("Pinned model not downloaded")
        for requested, expected in ((None, 1280), (640, 640)):
            with self.subTest(input_size=requested):
                detector = YoloTennisDetector(device="CPU", input_size=requested)
                result = detector.detect(np.zeros((1080, 1920, 3), np.uint8))
                self.assertEqual(result.balls, ())
                self.assertIn("CPU", result.device)
                self.assertEqual(result.input_size, (expected, expected))
                self.assertEqual(detector.confidence, .50)

    def test_fixed_graph_rejects_incompatible_size_before_compile(self):
        try:
            import openvino as ov
        except ImportError:
            self.skipTest("OpenVINO absent; use .venv-yolo")
        from yolo_tennis_detector import MODEL_DIRECTORY
        path = MODEL_DIRECTORY / MODELS["rjtpp"]["file"]
        if not path.is_file():
            self.skipTest("Pinned model not downloaded")
        model = ov.Core().read_model(str(path))
        model.reshape({model.input().get_any_name(): [1, 3, 640, 640]})
        core = Mock()
        core.read_model.return_value = model
        with patch("openvino.Core", return_value=core):
            with self.assertRaisesRegex(ValueError, "fixed input 640x640"):
                YoloTennisDetector(input_size=1280)
        core.compile_model.assert_not_called()

    def test_kjfk_pinned_graph_uses_960_and_clears_blank_frame(self):
        from yolo_tennis_detector import MODEL_DIRECTORY
        if not (MODEL_DIRECTORY / MODELS["kjfk"]["file"]).is_file():
            self.skipTest("Optional KJFK ONNX not prepared")
        try:
            import openvino
        except ImportError:
            self.skipTest("OpenVINO absent; use .venv-yolo")
        detector = YoloTennisDetector("kjfk", device="CPU")
        result = detector.detect(np.zeros((1080, 1920, 3), np.uint8))
        self.assertEqual(result.balls, ())
        self.assertEqual(result.input_size, (960, 960))
        self.assertEqual(result.model_name, "KJFK YOLOv8m")
        self.assertEqual(detector.confidence, .50)


class CameraArgumentTests(unittest.TestCase):
    def test_kjfk_selection_keeps_fifty_percent_threshold(self):
        from rtsp_tennis_camera import parse_args
        args = parse_args(["--detector", "kjfk"])
        self.assertEqual(args.detector, "kjfk")
        self.assertEqual(args.confidence, .50)
        self.assertIsNone(args.input_size)

    def test_onnx_downloader_defaults_do_not_include_local_export(self):
        from download_tennis_models import main
        with patch("download_tennis_models.download_model") as download:
            self.assertEqual(main([]), 0)
        self.assertEqual([call.args[0] for call in download.call_args_list], ["rjtpp", "camthink"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["kjfk"])

    def test_size_options_keep_confidence_at_fifty_percent(self):
        from rtsp_tennis_camera import parse_args
        for arguments, size in (([], None), (["--input-size", "1280"], 1280),
                                (["--input-size", "640"], 640)):
            args = parse_args(arguments)
            self.assertEqual(args.input_size, size)
            self.assertEqual(args.confidence, .50)

    def test_invalid_or_legacy_input_size_is_rejected(self):
        from rtsp_tennis_camera import parse_args
        for arguments in (["--input-size", "641"], ["--input-size", "2080"],
                          ["--detector", "legacy", "--input-size", "1280"]):
            with self.subTest(arguments=arguments), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    parse_args(arguments)


if __name__ == "__main__":
    unittest.main()
