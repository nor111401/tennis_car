"""Loopback-only external camera bridge for control_terminal. No robot control."""
import base64
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time

import cv2

from rtsp_tennis_camera import CameraStream, DetectionStream, STALE_SECONDS, parse_args


class FramePublisher:
    def __init__(self, reader):
        self.reader = reader
        self.lock = threading.Lock()
        self.key = None
        self.jpeg = None

    def payload(self):
        sample = self.reader.snapshot()
        age = time.monotonic() - sample.received_at
        live = (sample.frame is not None and sample.state == "实时画面"
                and 0 <= age < STALE_SECONDS)
        data = dict(live=live, sequence=sample.sequence, reconnects=sample.reconnects,
                    status=sample.state if not sample.state == "实时画面" or live else "等待新画面",
                    model=sample.detector_name, fps=sample.detection_fps,
                    inferenceMs=sample.inference_ms, ageMs=max(0, age * 1000) if live else None,
                    balls=[], jpeg=None)
        if live:
            key = (sample.reconnects, sample.sequence)
            with self.lock:
                if key != self.key:
                    h, w = sample.frame.shape[:2]
                    scale = min(1, 960 / max(h, w))
                    frame = cv2.resize(sample.frame, (round(w*scale), round(h*scale)))
                    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 82])
                    if not ok:
                        raise RuntimeError("JPEG encoding failed")
                    self.jpeg = base64.b64encode(encoded).decode("ascii")
                    self.key = key
                data.update(jpeg=self.jpeg, width=sample.frame.shape[1], height=sample.frame.shape[0],
                            balls=[asdict(ball) for ball in sample.detections])
        return data


def handler_for(publisher):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/frame":
                self.send_error(404)
                return
            try:
                body = json.dumps(publisher.payload(), ensure_ascii=False, allow_nan=False).encode("utf-8")
            except Exception:
                self.send_error(503, "Camera frame unavailable")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def log_message(self, *args):
            pass
    return Handler


def main():
    import getpass
    import os
    from urllib.parse import quote
    from yolo_tennis_detector import YoloTennisDetector
    args = parse_args()
    if args.detector == "legacy":
        raise SystemExit("Web bridge requires a YOLO detector")
    detector = YoloTennisDetector(args.detector, args.model, args.device, args.confidence,
                                  input_size=args.input_size)
    password = getpass.getpass("摄像头密码：") if args.ask_password else os.environ.get("TENNIS_CAMERA_PASSWORD", "")
    url = (f"rtsp://{args.host}:{args.port}/user={quote(args.user, safe='')}"
           f"&password={quote(password, safe='')}&channel={args.channel}&stream={args.stream}.sdp?")
    reader = DetectionStream(CameraStream(url, args.profile), detector, args.detect_max_fps)
    del password, url
    server = ThreadingHTTPServer(("127.0.0.1", 9010), handler_for(FramePublisher(reader)))
    server.daemon_threads = True
    reader.start()
    print(f"External camera bridge 127.0.0.1:9010 / {detector.model_name} / {detector.device}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        reader.stop()
        reader.join(timeout=7)


if __name__ == "__main__":
    main()
