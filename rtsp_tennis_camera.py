r"""Standalone RTSP tennis detection viewer; no robot control.

Run start_tennis_detection.cmd. See docs/RTSP_CAMERA_PREVIEW.md for configuration.
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field, replace
import getpass
import ipaddress
import math
import os
from pathlib import Path
import sys
import threading
import time
from urllib.parse import quote

# Keep backend diagnostics from printing URLs containing runtime credentials.
# TCP avoids requiring inbound UDP video ports on the Windows firewall.
os.environ["OPENCV_FFMPEG_LOGLEVEL"] = "-8"
os.environ["OPENCV_FFMPEG_DEBUG"] = "0"
os.environ["OPENCV_LOG_LEVEL"] = "SILENT"

try:
    import cv2
    import tkinter as tk
    from tkinter import ttk
    from PIL import Image, ImageTk
except ImportError:
    raise SystemExit(
        "缺少依赖，请使用 start_tennis_detection.cmd，或在独立虚拟环境中执行：\n"
        "python -m pip install -r requirements-tennis-camera.txt\n"
        "Python 还需要自带 Tkinter（Windows Python 安装器中的 Tcl/Tk 组件）。"
    ) from None

if hasattr(cv2, "setLogLevel"):
    cv2.setLogLevel(0)
elif hasattr(cv2.utils, "logging"):
    cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)

OPEN_TIMEOUT_MS = 5000
READ_TIMEOUT_MS = 3000
RETRY_SECONDS = 2.0
STALE_SECONDS = 1.5
FPS_WINDOW_SECONDS = 2.0

CAPTURE_OPTIONS = {
    "low-latency": (
        "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|max_delay;0"
        "|reorder_queue_size;0|analyzeduration;100000|probesize;32768"
        "|allowed_media_types;video"
    ),
    "compatible": "rtsp_transport;tcp",
}


def measured_fps(timestamps: deque[float], now: float) -> float:
    """Rate of distinct decoded/displayed frames, never UI timer callbacks."""
    while timestamps and timestamps[0] < now - FPS_WINDOW_SECONDS:
        timestamps.popleft()
    if len(timestamps) < 2:
        return 0.0
    return (len(timestamps) - 1) / max(now - timestamps[0], 0.001)


@dataclass
class StreamSnapshot:
    frame: object = field(default=None, repr=False)
    sequence: int = 0
    received_at: float = 0.0
    receive_fps: float = 0.0
    reported_fps: float = 0.0
    decoder_threads: int = 0
    read_ms: float = 0.0
    reconnects: int = 0
    state: str = "正在连接"
    detail: str = "等待摄像头响应"
    detection_enabled: bool = False
    detections: tuple = ()
    inference_ms: float = 0.0
    detection_fps: float = 0.0
    detection_size: tuple[int, int] = (0, 0)
    detection_warning: str = ""
    detector_name: str = ""
    inference_device: str = ""


class CameraStream(threading.Thread):
    """Decode continuously into one latest-frame slot; never queue old frames."""

    def __init__(self, url: str, profile: str = "low-latency"):
        super().__init__(name="rtsp-camera-reader", daemon=True)
        if profile not in CAPTURE_OPTIONS:
            raise ValueError("Unknown capture profile")
        self.profile = profile
        self._url = url
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._reconnect_event = threading.Event()
        self._latest = StreamSnapshot()
        self._received_times: deque[float] = deque(maxlen=600)

    def snapshot(self) -> StreamSnapshot:
        with self._lock:
            current = self._latest
            return StreamSnapshot(
                frame=current.frame,
                sequence=current.sequence,
                received_at=current.received_at,
                receive_fps=measured_fps(self._received_times, time.monotonic()),
                reported_fps=current.reported_fps,
                decoder_threads=current.decoder_threads,
                read_ms=current.read_ms,
                reconnects=current.reconnects,
                state=current.state,
                detail=current.detail,
            )

    def reconnect(self) -> None:
        self._reconnect_event.set()

    def stop(self) -> None:
        self._stop_event.set()
        self._reconnect_event.set()

    def _set_status(self, state: str, detail: str) -> None:
        with self._lock:
            self._latest.state = state
            self._latest.detail = detail
            self._received_times.clear()

    def run(self) -> None:
        # FFmpeg capture options are process-wide. This standalone viewer owns
        # one reader per process; configure before opening/reopening its stream.
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = CAPTURE_OPTIONS[self.profile]
        attempts = 0
        while not self._stop_event.is_set():
            self._reconnect_event.clear()
            self._set_status(
                "正在连接" if attempts == 0 else "正在重连", "等待摄像头响应"
            )
            with self._lock:
                self._latest.reconnects = attempts
            attempts += 1
            capture = cv2.VideoCapture()
            try:
                parameters = [
                    cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, OPEN_TIMEOUT_MS,
                    cv2.CAP_PROP_READ_TIMEOUT_MSEC, READ_TIMEOUT_MS,
                ]
                if self.profile == "low-latency":
                    # Automatic frame-parallel decoding can queue many frames;
                    # one decoder thread sustains this camera's 1080p stream.
                    parameters += [cv2.CAP_PROP_N_THREADS, 1]
                opened = capture.open(
                    self._url,
                    cv2.CAP_FFMPEG,
                    parameters,
                )
                if opened:
                    decoder_threads = int(capture.get(cv2.CAP_PROP_N_THREADS))
                    reported_fps = capture.get(cv2.CAP_PROP_FPS)
                    if not math.isfinite(reported_fps) or reported_fps < 0:
                        reported_fps = 0.0
                    while not (
                        self._stop_event.is_set() or self._reconnect_event.is_set()
                    ):
                        started = time.monotonic()
                        ok, frame = capture.read()
                        received_at = time.monotonic()
                        if not ok or frame is None:
                            break
                        with self._lock:
                            self._latest.frame = frame
                            self._latest.sequence += 1
                            self._latest.received_at = received_at
                            self._latest.reported_fps = reported_fps
                            self._latest.decoder_threads = decoder_threads
                            self._latest.read_ms = (received_at - started) * 1000
                            self._latest.state = "实时画面"
                            self._latest.detail = ""
                            self._received_times.append(received_at)
                self._set_status("连接中断", "请检查摄像头供电、网线、IP 和账号；将自动重试")
            except cv2.error:
                # Do not include the backend exception: it may contain the URL.
                self._set_status("读取失败", "视频解码或网络连接失败；将自动重试")
            finally:
                # Only this worker owns VideoCapture, including its release.
                capture.release()
            if not self._stop_event.is_set():
                self._reconnect_event.wait(RETRY_SECONDS)
        self._set_status("已停止", "")


class DetectionStream(threading.Thread):
    """Process a latest source frame and publish its boxes with that exact frame."""

    def __init__(self, source: CameraStream, detector, max_fps: float = 12.0):
        super().__init__(name="rtsp-tennis-detector", daemon=True)
        if not math.isfinite(max_fps) or not 0 < max_fps <= 60:
            raise ValueError("Detection max_fps must be in (0, 60]")
        self.source = source
        self.detector = detector
        self.profile = source.profile
        self.max_fps = max_fps
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._result: StreamSnapshot | None = None
        self._detected_times: deque[float] = deque(maxlen=600)
        self._model_fields = {
            "detector_name": getattr(detector, "model_name", "原轻量网球模型"),
            "inference_device": getattr(detector, "device", "CPU"),
            "detection_warning": getattr(detector, "warning", ""),
        }

    def start(self) -> None:
        self.source.start()
        super().start()

    def stop(self) -> None:
        self._stop_event.set()
        self.source.stop()

    def reconnect(self) -> None:
        self.source.reconnect()

    def join(self, timeout=None) -> None:
        started = time.monotonic()
        super().join(timeout)
        remaining = None if timeout is None else max(0, timeout - (time.monotonic() - started))
        self.source.join(remaining)

    def snapshot(self) -> StreamSnapshot:
        source = self.source.snapshot()
        with self._lock:
            result = self._result
            if source.state != "实时画面":
                self._detected_times.clear()
                return replace(source, detection_enabled=True, detections=(), **self._model_fields)
            if result is None or result.reconnects != source.reconnects:
                return replace(
                    source, frame=None, detection_enabled=True, detections=(),
                    state="正在检测", detail="等待当前连接的检测结果",
                    **self._model_fields,
                )
            return replace(
                result, receive_fps=source.receive_fps,
                detection_fps=measured_fps(self._detected_times, time.monotonic()),
            )

    def run(self) -> None:
        last_sequence = -1
        next_detection = 0.0
        while not self._stop_event.is_set():
            source = self.source.snapshot()
            now = time.monotonic()
            if (
                source.state != "实时画面" or source.frame is None
                or source.sequence == last_sequence or now < next_detection
                or now - source.received_at >= STALE_SECONDS
            ):
                self._stop_event.wait(0.005)
                continue
            last_sequence = source.sequence
            try:
                detected = self.detector.detect(source.frame)
                result = replace(
                    source, detection_enabled=True, detections=detected.balls,
                    inference_ms=detected.inference_ms, detection_size=detected.input_size,
                    detection_warning=detected.warning,
                    detector_name=detected.model_name,
                    inference_device=detected.device,
                )
            except Exception as exc:
                # The model error must be visible rather than silently falling
                # back to color-only inference or painting a previous result.
                result = replace(
                    source, detection_enabled=True, detections=(), state="检测失败",
                    detail=f"模型推理异常（{type(exc).__name__}），请检查模型与运行环境",
                    **self._model_fields,
                )
            completed_at = time.monotonic()
            with self._lock:
                if self._result is None or self._result.reconnects != result.reconnects:
                    self._detected_times.clear()
                self._result = result
                if result.state == "实时画面":
                    self._detected_times.append(completed_at)
            # Limit starts, without queuing intermediate frames while inference
            # is busy. Keep the original received_at to include inference age.
            next_detection = now + 1.0 / self.max_fps


from ground_calibration import GroundPanel


class PreviewWindow:
    def __init__(self, root: tk.Tk, reader: CameraStream, host: str, stream: int):
        self.root = root
        self.reader = reader
        self.host = host
        self.stream_name = "主码流" if stream == 0 else "副码流"
        self.profile_name = "低延迟" if reader.profile == "low-latency" else "兼容模式"
        self.started_at = time.monotonic()
        self._closed = False
        self._photo = None
        self._drawn_sequence = -1
        self._drawn_size = (0, 0)
        self._displayed_times: deque[float] = deque(maxlen=600)
        self.last_display_fps = 0.0
        self._last_stats_update = 0.0
        self._video_visible = False

        root.title(f"网球目标检测 · {host} · {self.stream_name}")
        root.geometry(
            f"{min(1280, root.winfo_screenwidth() - 80)}x"
            f"{min(760, root.winfo_screenheight() - 100)}"
        )
        root.minsize(800, 500)
        root.configure(background="#111827")
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda _event: self.close())
        root.bind("q", lambda _event: self.close())
        root.bind("Q", lambda _event: self.close())
        root.bind("r", lambda _event: reader.reconnect())
        root.bind("R", lambda _event: reader.reconnect())
        root.bind("<F11>", self._toggle_fullscreen)

        footer = ttk.Frame(root, padding=(12, 6))
        footer.pack(side="bottom", fill="x")
        ttk.Label(footer, text="Q / Esc 退出    F11 全屏    R 重新连接").pack(side="left")
        ttk.Button(footer, text="退出", command=self.close).pack(side="right", padx=(8, 0))
        ttk.Button(footer, text="重新连接", command=reader.reconnect).pack(side="right")
        self.canvas = tk.Canvas(root, background="#080d16", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.ground = GroundPanel(root, self.canvas)
        self._image_item = self.canvas.create_image(0, 0, anchor="center")
        self._message_item = self.canvas.create_text(
            0, 0, fill="#cbd5e1", font=("Microsoft YaHei UI", 17), justify="center"
        )
        self._panel_item = self.canvas.create_rectangle(
            12, 12, 530, 200, fill="#111827", outline="#334155"
        )
        self._stats_item = self.canvas.create_text(
            26, 24, anchor="nw", fill="#e2e8f0",
            font=("Microsoft YaHei UI", 12),
        )
        reader.start()
        self._refresh()

    def _toggle_fullscreen(self, _event=None) -> None:
        self.root.attributes("-fullscreen", not self.root.attributes("-fullscreen"))

    def _refresh(self) -> None:
        if self._closed:
            return
        now = time.monotonic()
        sample = self.reader.snapshot()
        width = max(self.canvas.winfo_width(), 1)
        height = max(self.canvas.winfo_height(), 1)
        age = now - sample.received_at if sample.received_at else None
        live = sample.state == "实时画面" and age is not None and age < STALE_SECONDS
        resolution = "等待视频"
        if sample.frame is not None:
            frame_height, frame_width = sample.frame.shape[:2]
            resolution = f"{frame_width} × {frame_height}"
        if live:
            is_new = sample.sequence != self._drawn_sequence
            if is_new or (width, height) != self._drawn_size:
                ratio = min(width / frame_width, height / frame_height)
                # Resize before color conversion to avoid full-resolution RGB
                # and Pillow copies for a smaller preview window.
                image_bgr = cv2.resize(
                    sample.frame,
                    (max(1, round(frame_width * ratio)), max(1, round(frame_height * ratio))),
                    interpolation=cv2.INTER_LINEAR,
                )
                image = Image.fromarray(cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB))
                self._photo = ImageTk.PhotoImage(image, master=self.root)
                self.canvas.itemconfigure(self._image_item, image=self._photo)
                self._drawn_sequence = sample.sequence
                self._drawn_size = (width, height)
                if is_new:
                    self._displayed_times.append(now)
                self.canvas.coords(self._image_item, width / 2, height / 2)
                self._draw_detections(sample, width, height, image.width, image.height)
                self.ground.update(((width-image.width)/2, (height-image.height)/2,
                                    image.width, image.height), sample.detections)
            if not self._video_visible:
                self.canvas.itemconfigure(self._image_item, state="normal")
                self.canvas.itemconfigure(self._message_item, state="hidden")
                self._video_visible = True
        else:
            self.canvas.itemconfigure(self._image_item, state="hidden")
            if self.ground.viewport:
                self.ground.update(None, ())
            self.canvas.delete("detection")
            self._video_visible = False
            message = (
                "等待新画面\n当前没有新视频帧，请检查摄像头连接"
                if sample.state == "实时画面" else f"{sample.state}\n{sample.detail}"
            )
            self.canvas.coords(self._message_item, width / 2, height * 0.65)
            self.canvas.itemconfigure(
                self._message_item, text=message, state="normal", width=max(1, width - 40)
            )

        display_fps = measured_fps(self._displayed_times, now)
        self.last_display_fps = display_fps
        # Updating six lines of Canvas text on every video poll needlessly
        # rerenders the font and competes with actual frame presentation.
        if now - self._last_stats_update < 0.2:
            self.root.after(5, self._refresh)
            return
        self._last_stats_update = now
        elapsed = int(now - self.started_at)
        elapsed_text = f"{elapsed // 3600:02d}:{elapsed // 60 % 60:02d}:{elapsed % 60:02d}"
        state = sample.state if live or sample.state != "实时画面" else "等待新画面"
        age_text = f"{age * 1000:.0f} ms" if age is not None else "--"
        reported = f"{sample.reported_fps:.1f}" if sample.reported_fps else "--"
        stats = (
            f"{state}   |   {self.host}   {self.stream_name}\n"
            f"{self.profile_name} / TCP    解码 {sample.decoder_threads or '--'} 线程\n"
            f"接收 {sample.receive_fps:5.1f} FPS    显示 {display_fps:5.1f} FPS\n"
            f"原始分辨率 {resolution}    源标称 {reported} FPS\n"
            f"取帧 {sample.read_ms:.1f} ms    本地帧龄 {age_text}\n"
            f"累计 {sample.sequence} 帧    重连 {sample.reconnects} 次    {elapsed_text}"
        )
        if sample.detection_enabled:
            detected_width, detected_height = sample.detection_size
            stats += (
                f"\n{sample.detector_name} | {sample.inference_device}"
                f"\n网球 {len(sample.detections) if live else 0} 个    "
                f"检测 {sample.detection_fps:.1f} FPS / {sample.inference_ms:.1f} ms"
                f"\n模型输入 {detected_width} × {detected_height}（完整视野）"
            )
            if sample.detection_warning:
                stats += "\n" + sample.detection_warning
        visibility = "normal" if self.ground.info.get() and not self.ground.selecting else "hidden"
        self.canvas.itemconfigure(self._panel_item, state=visibility)
        self.canvas.itemconfigure(self._stats_item, text=stats, state=visibility)
        bounds = self.canvas.bbox(self._stats_item)
        if bounds:
            self.canvas.coords(
                self._panel_item, bounds[0] - 14, bounds[1] - 12,
                bounds[2] + 14, bounds[3] + 12,
            )
        # Keep the information panel above detection labels drawn later.
        self.canvas.tag_raise(self._panel_item)
        self.canvas.tag_raise(self._stats_item)
        self.root.after(5, self._refresh)

    def _draw_detections(self, sample, width, height, image_width, image_height):
        self.canvas.delete("detection")
        offset_x = (width - image_width) / 2
        offset_y = (height - image_height) / 2
        for ball in sample.detections:
            x1 = offset_x + ball.x * image_width
            y1 = offset_y + ball.y * image_height
            x2 = x1 + ball.width * image_width
            y2 = y1 + ball.height * image_height
            self.canvas.create_rectangle(
                x1, y1, x2, y2, outline="#22c55e", width=2, tags="detection",
            )
            label_y = max(offset_y + 20, y1 - 3)
            self.canvas.create_text(
                x1 + 1, label_y + 1, anchor="sw", text=f"tennis_ball {ball.confidence:.0%}",
                fill="#000000", font=("Segoe UI", 11, "bold"), tags="detection",
            )
            self.canvas.create_text(
                x1, label_y, anchor="sw", text=f"tennis_ball {ball.confidence:.0%}",
                fill="#4ade80", font=("Segoe UI", 11, "bold"), tags="detection",
            )
        self.canvas.tag_raise(self._panel_item)
        self.canvas.tag_raise(self._stats_item)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self.reader.stop()
            self.root.destroy()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="RTSP 网球目标检测（本地YOLO / 原轻量模型）")
    parser.add_argument("--host", type=ipaddress.IPv4Address, default="192.168.1.10", help="摄像头 IPv4 地址")
    parser.add_argument("--port", type=int, default=554, help="RTSP 端口，默认 554")
    parser.add_argument("--stream", type=int, choices=(0, 1), default=0, help="0 主码流，1 副码流")
    parser.add_argument("--channel", type=int, default=1, help="视频通道，默认 1")
    parser.add_argument(
        "--profile", choices=tuple(CAPTURE_OPTIONS), default="low-latency",
        help="low-latency 低延迟（默认）；compatible 原始兼容参数",
    )
    parser.add_argument("--user", default=os.environ.get("TENNIS_CAMERA_USER", "admin"), help="本地取流用户名")
    parser.add_argument("--ask-password", action="store_true", help="启动时隐藏输入取流密码，不保存")
    parser.add_argument("--duration", type=float, default=0, help="自动关闭秒数；0 表示持续显示")
    parser.add_argument("--detector", choices=("rjtpp", "camthink", "kjfk", "legacy"), default="rjtpp", help="网球模型：rjtpp(v8n) / kjfk(v8m) / camthink / legacy")
    parser.add_argument("--model", type=Path, default=None, help="可选本地模型路径：YOLO用ONNX，legacy用NPZ")
    parser.add_argument("--device", choices=("AUTO", "GPU", "CPU"), default="AUTO", help="YOLO推理设备；AUTO优先Intel GPU")
    parser.add_argument("--confidence", type=float, default=0.50, help="YOLO置信度门槛，默认0.50")
    parser.add_argument("--input-size", type=int, default=None, help="YOLO输入边长：RJTPP默认1280，KJFK默认960，固定模型沿用原尺寸；可设640作对照")
    parser.add_argument("--detect-max-side", type=int, default=1280, help="仅legacy：输入最长边，默认1280")
    parser.add_argument("--detect-max-fps", type=float, default=12.0, help="最大检测频率，默认12 FPS")
    parser.add_argument("--detect-min-area", type=float, default=None, help="仅legacy：最小球面积比例，默认沿用原配置")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1～65535 之间")
    if args.channel < 1:
        parser.error("通道必须大于等于 1")
    if not math.isfinite(args.duration) or args.duration < 0:
        parser.error("持续时间必须为非负有限秒数")
    if not 320 <= args.detect_max_side <= 3840:
        parser.error("检测最长边必须在320～3840之间")
    if not math.isfinite(args.detect_max_fps) or not 0 < args.detect_max_fps <= 60:
        parser.error("检测频率必须大于0且不超过60 FPS")
    if args.detect_min_area is not None and not 0 < args.detect_min_area <= 1:
        parser.error("最小球面积比例必须大于0且不超过1")
    if not 0 < args.confidence <= 1:
        parser.error("置信度门槛必须大于0且不超过1")
    if args.input_size is not None:
        if args.detector == "legacy":
            parser.error("--input-size仅用于YOLO；legacy请使用--detect-max-side")
        if not 320 <= args.input_size <= 2048 or args.input_size % 32:
            parser.error("YOLO输入边长必须是320～2048之间的32倍数")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    print(f"正在加载网球模型：{args.detector}，请稍候……", flush=True)
    try:
        if args.detector == "legacy":
            from rtsp_tennis_detector import DEFAULT_MODEL, TennisDetector
            detector = TennisDetector(args.model or DEFAULT_MODEL, args.detect_max_side, args.detect_min_area)
        else:
            from yolo_tennis_detector import YoloTennisDetector
            detector = YoloTennisDetector(args.detector, args.model, args.device, args.confidence,
                                          input_size=args.input_size)
    except (ImportError, OSError, ValueError, KeyError, RuntimeError) as exc:
        detail = str(exc) if isinstance(exc, ValueError) else "请检查模型文件和运行环境；详见使用说明。"
        print(f"模型加载失败（{type(exc).__name__}）：{detail}", file=sys.stderr)
        return 1
    print(f"模型已就绪：{getattr(detector, 'model_name', '原轻量网球模型')} / {getattr(detector, 'device', 'CPU')}", flush=True)
    if args.detector != "legacy":
        print(f"YOLO输入：{detector.input_size[0]}×{detector.input_size[1]}；置信度门槛：{args.confidence:.0%}", flush=True)
    password = (
        getpass.getpass("摄像头取流密码（输入隐藏）：")
        if args.ask_password else os.environ.get("TENNIS_CAMERA_PASSWORD", "")
    )
    url = (
        f"rtsp://{args.host}:{args.port}/user={quote(args.user, safe='')}"
        f"&password={quote(password, safe='')}&channel={args.channel}"
        f"&stream={args.stream}.sdp?"
    )
    del password
    try:
        root = tk.Tk()
    except tk.TclError:
        print("无法创建预览窗口，请在有桌面显示的 Windows 会话中运行。", file=sys.stderr)
        return 1
    reader = CameraStream(url, args.profile)
    reader = DetectionStream(reader, detector, args.detect_max_fps)
    del url
    preview = PreviewWindow(root, reader, str(args.host), args.stream)
    if args.duration:
        root.after(max(1, int(args.duration * 1000)), preview.close)
    print(f"摄像头预览：{args.host}:{args.port}；Q / Esc 退出，R 重连，F11 全屏。")
    try:
        root.mainloop()
    except KeyboardInterrupt:
        preview.close()
    finally:
        reader.stop()
        reader.join(timeout=max(OPEN_TIMEOUT_MS, READ_TIMEOUT_MS) / 1000 + 2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
