"""Restore the pinned KJFK checkpoint and export it locally; no camera or uploads.

Run with the separate export environment described in models/tennis_yolo/README.md.
The viewer needs only the resulting ONNX, never PyTorch or Ultralytics.
"""

import hashlib
import importlib
import os
from pathlib import Path
import urllib.request

from yolo_tennis_detector import MODEL_DIRECTORY, MODELS

SPECIFICATION = MODELS["kjfk"]
SOURCE_URL = (
    "https://huggingface.co/kjfk/tennis-ball-detector-yolov8m/resolve/"
    + SPECIFICATION["source_revision"] + "/ball_finetuned.pt"
)
ALLOWED_GLOBALS = {
    "ultralytics.nn.modules.conv.Concat", "ultralytics.nn.modules.conv.Conv",
    "ultralytics.nn.modules.block.C2f", "ultralytics.nn.modules.block.Bottleneck",
    "ultralytics.nn.modules.block.SPPF", "ultralytics.nn.modules.block.DFL",
    "ultralytics.nn.modules.head.Detect", "ultralytics.nn.tasks.DetectionModel",
    "torch.nn.modules.batchnorm.BatchNorm2d", "torch.nn.modules.container.Sequential",
    "torch.nn.modules.container.ModuleList", "torch.nn.modules.pooling.MaxPool2d",
    "torch.nn.modules.conv.Conv2d", "torch.nn.modules.linear.Identity",
    "torch.nn.modules.activation.SiLU", "torch.nn.modules.upsampling.Upsample",
}


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare():
    destination = MODEL_DIRECTORY / SPECIFICATION["file"]
    if destination.exists():
        if sha256(destination) != SPECIFICATION["sha256"]:
            raise ValueError("Existing ONNX differs; preserve and inspect it before exporting")
        print("KJFK ONNX already verified")
        return
    cache = MODEL_DIRECTORY / "cache" / "kjfk"
    cache.mkdir(parents=True, exist_ok=True)
    source = cache / "ball_finetuned.pt"
    if not source.exists():
        partial = source.with_suffix(".partial")
        request = urllib.request.Request(SOURCE_URL, headers={"User-Agent": "tennis-local-model-export/1.0"})
        total = 0
        try:
            with urllib.request.urlopen(request, timeout=60) as response, partial.open("wb") as output:
                while chunk := response.read(1024 * 1024):
                    total += len(chunk)
                    if total > 80 * 1024 * 1024:
                        raise ValueError("Unexpectedly large source checkpoint")
                    output.write(chunk)
            if sha256(partial) != SPECIFICATION["source_sha256"]:
                raise ValueError("Source SHA256 mismatch")
            partial.replace(source)
        finally:
            partial.unlink(missing_ok=True)
    if sha256(source) != SPECIFICATION["source_sha256"]:
        raise ValueError("Existing checkpoint SHA256 mismatch; preserve and inspect it")

    os.environ["YOLO_CONFIG_DIR"] = str(cache / "config")
    os.environ["YOLO_AUTOINSTALL"] = "false"
    os.environ["YOLO_OFFLINE"] = "true"
    os.environ["CI"] = "true"
    import onnx
    import torch
    from ultralytics import YOLO

    unsafe = set(torch.serialization.get_unsafe_globals_in_checkpoint(source))
    if not unsafe <= ALLOWED_GLOBALS:
        raise ValueError("Unexpected checkpoint globals; not loaded")
    classes = [getattr(importlib.import_module(name.rsplit(".", 1)[0]), name.rsplit(".", 1)[1])
               for name in ALLOWED_GLOBALS]
    with torch.serialization.safe_globals(classes):
        checkpoint = torch.load(source, map_location="cpu", weights_only=True)
    model = checkpoint["model"].float().eval()
    labels = list(model.names.values()) if isinstance(model.names, dict) else model.names
    if len(labels) != 1 or "".join(c for c in str(labels[0]).lower() if c.isalnum()) != "tennisball":
        raise ValueError("Checkpoint is not a single-class tennis-ball detector")
    model.task = "detect"
    wrapper = YOLO("yolov8m.yaml", task="detect")
    wrapper.model = model
    wrapper.model.pt_path = str(source)
    wrapper.ckpt_path = str(source)
    wrapper.overrides = {"task": "detect", "imgsz": 960}
    exported = wrapper.export(format="onnx", imgsz=960, dynamic=True, simplify=False,
                              opset=17, nms=False, device="cpu", batch=1)
    graph = onnx.load(str(exported))
    metadata = {item.key: item.value for item in graph.metadata_props}
    # Canonical build metadata for the pinned exporter; no machine paths/timestamps.
    metadata.update(date="2026-12-17",
                    description="KJFK single-class YOLOv8m tennis-ball detector; locally exported",
                    source_revision=SPECIFICATION["source_revision"],
                    source_sha256=SPECIFICATION["source_sha256"])
    onnx.helper.set_model_props(graph, metadata)
    onnx.checker.check_model(graph)
    candidate = destination.with_suffix(".partial")
    onnx.save(graph, str(candidate))
    if sha256(candidate) != SPECIFICATION["sha256"]:
        raise ValueError("Export differs from pinned ONNX; candidate preserved for inspection")
    candidate.replace(destination)
    print(f"KJFK ONNX verified: {destination.stat().st_size} bytes")


if __name__ == "__main__":
    try:
        prepare()
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        print(f"KJFK preparation failed ({type(exc).__name__}); see models/tennis_yolo/README.md")
        raise SystemExit(1) from None
