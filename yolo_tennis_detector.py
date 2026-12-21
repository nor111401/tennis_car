"""Local, single-class tennis ONNX inference. No camera or vehicle side effects."""

from __future__ import annotations

import ast
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import time

import cv2
import numpy as np

from rtsp_tennis_detector import BallDetection, DetectionResult


MODEL_DIRECTORY = Path(__file__).parent / "models" / "tennis_yolo"
MODELS = {
    "rjtpp": {
        "file": "rjtpp_yolov8n.onnx", "title": "RJTPP YOLOv8n",
        "sha256": "0020f0356923712947d223fcbbe053748ee862f5642c963041a6dc67ca8f910d",
        "url": "https://huggingface.co/RJTPP/tennis-ball-detection/resolve/3238501e7ae64322313df7521c62adcb4e3a3ef9/best.onnx",
    },
    "camthink": {
        "file": "camthink_yolov8.onnx", "title": "CamThink YOLOv8 (RJTPP)",
        "sha256": "1cdcaae253627500c618d73a2e1ef5f41946aa831b75f8221d33a6a37ad34c8a",
        "url": "https://model.camthink.ai/models/tennis-ball-detection-yolov8/download?file_id=624",
    },
    "kjfk": {
        "file": "kjfk_yolov8m.onnx", "title": "KJFK YOLOv8m",
        "sha256": "e25b4af7b2452b113f752f4f1f0a75f598213ba353471a43cfc3326e420f737d",
        "url": None, "input_size": 960,
        "source_revision": "2c87e925b73bc47b092f758e9275bd6eb6396e0e",
        "source_sha256": "980c68ac1573052283fc1b8c5da37d494a7a6f4c56c8d00fd16ec851c147c021",
    },
}


@dataclass(frozen=True)
class Letterbox:
    source_width: int
    source_height: int
    input_width: int
    input_height: int
    resized_width: int
    resized_height: int
    left: int
    top: int


def prepare_frame(frame: np.ndarray, input_size: tuple[int, int]):
    """Letterbox the entire BGR frame, then produce RGB float32 NCHW."""
    if frame.ndim != 3 or frame.shape[2] != 3 or not all(frame.shape[:2]):
        raise ValueError("Expected a nonempty BGR image")
    height, width = frame.shape[:2]
    target_width, target_height = input_size
    ratio = min(target_width / width, target_height / height)
    resized_width, resized_height = max(1, round(width * ratio)), max(1, round(height * ratio))
    left, top = (target_width - resized_width) // 2, (target_height - resized_height) // 2
    canvas = np.full((target_height, target_width, 3), 114, dtype=np.uint8)
    canvas[top:top + resized_height, left:left + resized_width] = cv2.resize(
        frame, (resized_width, resized_height), interpolation=cv2.INTER_LINEAR,
    )
    tensor = np.ascontiguousarray(canvas[:, :, ::-1].transpose(2, 0, 1)[None], dtype=np.float32)
    tensor /= 255.0
    return tensor, Letterbox(width, height, target_width, target_height,
                             resized_width, resized_height, left, top)


def decode_output(output: np.ndarray, geometry: Letterbox, confidence: float,
                  layout: str = "yolov8", iou_threshold: float = 0.45):
    """Decode only the verified one-class formats; coordinates stay full-frame."""
    values = np.asarray(output)
    if values.ndim != 3 or values.shape[0] != 1:
        raise ValueError("Expected one YOLO output with batch size one")
    values = values[0]
    if layout == "yolov8":
        if values.shape[0] == 5:
            values = values.T
        if values.shape[1] != 5:
            raise ValueError("Expected single-class YOLOv8 [1,5,N] output")
        values = values[np.isfinite(values).all(axis=1) & (values[:, 4] >= confidence)]
        boxes = np.empty((len(values), 4), dtype=np.float32)
        boxes[:, :2] = values[:, :2] - values[:, 2:4] / 2
        boxes[:, 2:] = values[:, :2] + values[:, 2:4] / 2
    elif layout == "end2end":
        if values.shape[1] != 6:
            raise ValueError("Expected YOLO end-to-end [1,N,6] output")
        values = values[np.isfinite(values).all(axis=1) & (values[:, 4] >= confidence)
                        & (values[:, 5] == 0)]
        boxes = values[:, :4].copy()
    else:
        raise ValueError("Unsupported YOLO output layout")
    # Clip letterbox padding before NMS; padding-only boxes have zero area.
    boxes[:, (0, 2)] = np.clip((boxes[:, (0, 2)] - geometry.left) / geometry.resized_width, 0, 1)
    boxes[:, (1, 3)] = np.clip((boxes[:, (1, 3)] - geometry.top) / geometry.resized_height, 0, 1)
    widths = boxes[:, 2] - boxes[:, 0]
    heights = boxes[:, 3] - boxes[:, 1]
    valid = (widths > 0) & (heights > 0) & (values[:, 4] <= 1)
    boxes, values = boxes[valid], values[valid]
    if not len(values):
        return ()
    xywh = np.column_stack((boxes[:, :2], boxes[:, 2:] - boxes[:, :2]))
    # YOLOv8 has no objectness column: the fifth value IS the class score.
    indices = cv2.dnn.NMSBoxes(xywh.tolist(), values[:, 4].tolist(),
                               max(0.0, confidence - 1e-7), iou_threshold)
    return tuple(BallDetection(*(float(v) for v in xywh[i]), float(values[i, 4]))
                 for i in np.asarray(indices, dtype=int).reshape(-1)[:100])


class YoloTennisDetector:
    def __init__(self, model_name="rjtpp", model_path=None, device="AUTO", confidence=0.50,
                 input_size=None):
        if model_name not in MODELS or device not in ("AUTO", "GPU", "CPU"):
            raise ValueError("Unknown tennis model or device")
        if not 0 < confidence <= 1:
            raise ValueError("Confidence must be in (0, 1]")
        if input_size is not None and (type(input_size) is not int
                                      or not 320 <= input_size <= 2048 or input_size % 32):
            raise ValueError("Input size must be a multiple of 32 between 320 and 2048")
        specification = MODELS[model_name]
        path = Path(model_path) if model_path else MODEL_DIRECTORY / specification["file"]
        if not path.is_file():
            script = "prepare_tennis_yolov8m.py" if model_name == "kjfk" else "download_tennis_models.py"
            raise FileNotFoundError(f"Model missing; run {script}")
        if not model_path and hashlib.sha256(path.read_bytes()).hexdigest() != specification["sha256"]:
            raise ValueError("Model SHA256 mismatch; download the pinned artifact again")
        # OpenVINO's conversion-tools import enables usage telemetry by default.
        # Its supported CI opt-out suppresses that import-time telemetry only;
        # restore the environment immediately, before camera/worker startup.
        previous_ci = os.environ.get("CI")
        try:
            os.environ["CI"] = "true"
            import openvino as ov
        finally:
            if previous_ci is None:
                os.environ.pop("CI", None)
            else:
                os.environ["CI"] = previous_ci
        core = ov.Core()
        model = core.read_model(str(path))
        if len(model.inputs) != 1 or len(model.outputs) != 1:
            raise ValueError("Only single-input, single-output tennis detectors are supported")
        try:
            names = ast.literal_eval(model.get_rt_info(["framework", "names"]).value)
        except (RuntimeError, ValueError, SyntaxError) as exc:
            raise ValueError("Missing tennis class metadata") from exc
        labels = list(names.values()) if isinstance(names, dict) else names
        if (not isinstance(labels, list) or len(labels) != 1
                or "".join(c for c in str(labels[0]).lower() if c.isalnum()) != "tennisball"):
            raise ValueError("Expected exactly one tennis class; generic sports-ball models are unsupported")
        shape = model.input().partial_shape
        if shape.rank.get_length() != 4 or not shape[1].compatible(ov.Dimension(3)):
            raise ValueError("Expected NCHW RGB input")
        if shape.is_dynamic:
            side = input_size or specification.get("input_size", 1280)
            target_shape = [1, 3, side, side]
            if not shape.compatible(ov.PartialShape(target_shape)):
                raise ValueError(f"Model input does not support {side}x{side}")
            model.reshape({model.input().get_any_name(): target_shape})
        batch, channels, height, width = model.input().shape
        if batch != 1 or channels != 3 or not (32 <= width <= 2048 and 32 <= height <= 2048):
            raise ValueError("Unsupported input dimensions")
        if input_size is not None and (width != input_size or height != input_size):
            raise ValueError(f"Model has fixed input {width}x{height}; requested {input_size}x{input_size}")
        self.input_size = (int(width), int(height))
        output_shape = model.output().partial_shape
        if output_shape.rank.get_length() != 3:
            raise ValueError("Expected rank-three YOLO output")
        self.layout = "end2end" if output_shape[-1].is_static and output_shape[-1].get_length() == 6 else "yolov8"
        if model_name == "rjtpp" or model_name == "camthink":
            self.layout = "yolov8"
        target = "GPU" if device == "AUTO" and "GPU" in core.available_devices else device
        if target == "AUTO":
            target = "CPU"
        self.warning = ""
        try:
            compiled = core.compile_model(model, target, {"PERFORMANCE_HINT": "LATENCY"})
        except RuntimeError:
            if device != "AUTO" or target != "GPU":
                raise
            self.warning = "GPU不可用，已回退CPU"
            compiled = core.compile_model(model, "CPU", {"PERFORMANCE_HINT": "LATENCY"})
        self.device = "OpenVINO " + ",".join(str(v) for v in compiled.get_property("EXECUTION_DEVICES"))
        self.model_name = specification["title"] if model_path is None else "自定义网球ONNX"
        self.confidence = confidence
        self.request = compiled.create_infer_request()
        # Validate the actual graph output before opening a camera window.
        self.request.infer({0: np.zeros((1, 3, height, width), dtype=np.float32)})
        decode_output(self.request.get_output_tensor().data, Letterbox(width, height, width, height, width, height, 0, 0),
                      confidence, self.layout)

    def detect(self, frame_bgr: np.ndarray) -> DetectionResult:
        started = time.perf_counter()
        tensor, geometry = prepare_frame(frame_bgr, self.input_size)
        self.request.infer({0: tensor})
        balls = decode_output(self.request.get_output_tensor().data, geometry, self.confidence, self.layout)
        return DetectionResult(balls, (time.perf_counter() - started) * 1000, self.input_size,
                               self.warning, self.model_name, self.device)
