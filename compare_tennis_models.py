"""Compare local images on identical inputs, or benchmark blank frames only.

Detection counts/scores without human annotations are not accuracy or recall.
"""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import statistics

import cv2
import numpy as np

from yolo_tennis_detector import YoloTennisDetector


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--images", nargs="+", type=Path, help="Local unmodified camera images, up to 30")
    inputs.add_argument("--benchmark", action="store_true", help="8 blank 1080p frames: speed only, no accuracy test")
    parser.add_argument("--device", choices=("AUTO", "CPU", "GPU"), default="AUTO")
    parser.add_argument("--output", type=Path, default=Path("tmp/tennis-model-comparison"))
    args = parser.parse_args(argv)
    if args.images and len(args.images) > 30:
        parser.error("At most 30 images per comparison")
    frames = []
    if args.benchmark:
        frames = [np.zeros((1080, 1920, 3), np.uint8) for _ in range(8)]
    else:
        for path in args.images:
            frame = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
            if frame is None:
                parser.error(f"Cannot decode local image: {path}")
            frames.append(frame)
    args.output.mkdir(parents=True, exist_ok=True)
    report = {"purpose": "blank-frame speed only" if args.benchmark else "same-image detection comparison; no ground truth",
              "confidence_threshold": .50, "frames": len(frames), "models": {}}
    runs = {}
    # Keep the existing 1280 baseline and add a matched-size 960 control.
    for label, model_name, size in (("rjtpp_1280", "rjtpp", 1280),
                                    ("rjtpp_960", "rjtpp", 960), ("kjfk_960", "kjfk", 960)):
        detector = YoloTennisDetector(model_name, device=args.device, input_size=size, confidence=.50)
        for _ in range(2):
            detector.detect(frames[0])
        results = [detector.detect(frame) for frame in frames]
        runs[label] = results
        summary = {"device": detector.device, "input_size": detector.input_size,
                   "median_inference_ms": round(statistics.median(r.inference_ms for r in results), 2),
                   "frames_with_detections": sum(bool(r.balls) for r in results),
                   "detections": [[asdict(ball) for ball in r.balls] for r in results]}
        report["models"][label] = summary
        print(label, json.dumps({k: v for k, v in summary.items() if k != "detections"}), flush=True)
    if not args.benchmark:
        # All panels use the same source pixels and their own same-frame boxes.
        for index, frame in enumerate(frames):
            panels = []
            height, width = frame.shape[:2]
            for label, results in runs.items():
                panel = frame.copy()
                for ball in results[index].balls:
                    left, top = int(ball.x * width), int(ball.y * height)
                    right, bottom = int((ball.x + ball.width) * width), int((ball.y + ball.height) * height)
                    cv2.rectangle(panel, (left, top), (right, bottom), (0, 255, 0), 2)
                    cv2.putText(panel, f"{ball.confidence:.2f}", (left, max(18, top - 5)),
                                cv2.FONT_HERSHEY_SIMPLEX, .6, (0, 255, 0), 2)
                panel = cv2.resize(panel, (640, max(1, round(height * 640 / width))))
                panel = cv2.copyMakeBorder(panel, 35, 0, 0, 0, cv2.BORDER_CONSTANT)
                cv2.putText(panel, label + " conf>=0.50", (10, 24), cv2.FONT_HERSHEY_SIMPLEX,
                            .65, (255, 255, 255), 1)
                panels.append(panel)
            encoded = cv2.imencode(".jpg", np.hstack(panels))[1]
            encoded.tofile(args.output / f"comparison_{index:03d}.jpg")
        report["source_images"] = [str(path.resolve()) for path in args.images]
    output = args.output / "report.json"
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Report: {output}; counts/scores are not accuracy measurements")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
