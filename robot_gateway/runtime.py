"""Camera, recognition, video and motor workers for the robot gateway."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
from threading import Condition, Event, Lock, Thread
import time

from camera_profile import CAMERA_WIDTH, CAMERA_HEIGHT, CAMERA_FPS, capture_frame, configure_camera, open_csi_camera

from .gyro import sample_gyro
from .homing import Station
from .core import GatewayMode, GatewayMotion, RobotGatewayCore, TaskMode
from .obstacle import ObstacleGuard, UltrasonicSampler
from .pickup_sensor import InfraredSample, InfraredSampler, PickupFeedback
from .video_geometry import camera_video_layout, compose_camera_video


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class RuntimeSettings:
    camera_enabled: bool = False
    camera_width: int = CAMERA_WIDTH
    camera_height: int = CAMERA_HEIGHT
    camera_fps: float = CAMERA_FPS
    video_fps: float = 15.0
    jpeg_quality: int = 78
    motor_output_enabled: bool = False
    mode_gpio_enabled: bool = False
    mode_gpio_pin: int = 17
    obstacle_enabled: bool = False
    obstacle_trigger_pin: int = 23
    obstacle_echo_pin: int = 24
    obstacle_enter_cm: float = 20.0
    obstacle_clear_cm: float = 30.0
    pickup_sensor_enabled: bool = False
    pickup_sensor_pin: int = 4
    pickup_sensor_debounce_seconds: float = 0.02
    pickup_sensor_timeout_seconds: float = 5.0
    boot_mode: GatewayMode = GatewayMode.AUTO
    gyro_enabled: bool = False

    @classmethod
    def from_environment(cls) -> "RuntimeSettings":
        boot_mode_value = os.environ.get(
            "TENNIS_GATEWAY_BOOT_MODE",
            GatewayMode.AUTO.value,
        ).strip().upper()
        try:
            boot_mode = GatewayMode(boot_mode_value)
        except ValueError as exc:
            raise ValueError(
                "TENNIS_GATEWAY_BOOT_MODE must be AUTO or PAUSED"
            ) from exc
        if boot_mode not in {GatewayMode.AUTO, GatewayMode.PAUSED}:
            raise ValueError("TENNIS_GATEWAY_BOOT_MODE must be AUTO or PAUSED")

        settings = cls(
            gyro_enabled=_env_bool("TENNIS_GYRO_ENABLE"),
            camera_enabled=_env_bool("TENNIS_GATEWAY_CAMERA_ENABLE"),
            camera_width=int(os.environ.get(
                "TENNIS_GATEWAY_CAMERA_WIDTH",
                str(CAMERA_WIDTH),
            )),
            camera_height=int(os.environ.get(
                "TENNIS_GATEWAY_CAMERA_HEIGHT",
                str(CAMERA_HEIGHT),
            )),
            camera_fps=float(os.environ.get(
                "TENNIS_GATEWAY_CAMERA_FPS",
                str(CAMERA_FPS),
            )),
            video_fps=float(os.environ.get("TENNIS_GATEWAY_VIDEO_FPS", "15")),
            jpeg_quality=int(os.environ.get("TENNIS_GATEWAY_JPEG_QUALITY", "78")),
            motor_output_enabled=_env_bool("TENNIS_MOTOR_ENABLE"),
            mode_gpio_enabled=_env_bool("TENNIS_MODE_GPIO_ENABLE"),
            mode_gpio_pin=int(os.environ.get("TENNIS_MODE_GPIO_PIN", "17")),
            obstacle_enabled=_env_bool("TENNIS_OBSTACLE_ENABLE"),
            obstacle_trigger_pin=int(os.environ.get("TENNIS_OBSTACLE_TRIG_PIN", "23")),
            obstacle_echo_pin=int(os.environ.get("TENNIS_OBSTACLE_ECHO_PIN", "24")),
            obstacle_enter_cm=float(os.environ.get("TENNIS_OBSTACLE_ENTER_CM", "20")),
            obstacle_clear_cm=float(os.environ.get("TENNIS_OBSTACLE_CLEAR_CM", "30")),
            pickup_sensor_enabled=_env_bool("TENNIS_PICKUP_SENSOR_ENABLE"),
            pickup_sensor_pin=int(os.environ.get("TENNIS_PICKUP_SENSOR_PIN", "4")),
            pickup_sensor_debounce_seconds=float(os.environ.get("TENNIS_PICKUP_SENSOR_DEBOUNCE_SECONDS", "0.02")),
            pickup_sensor_timeout_seconds=float(os.environ.get("TENNIS_PICKUP_SENSOR_TIMEOUT_SECONDS", "5")),
            boot_mode=boot_mode,
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if not 320 <= self.camera_width <= 2592:
            raise ValueError(
                "TENNIS_GATEWAY_CAMERA_WIDTH must be within [320, 2592]"
            )
        if not 240 <= self.camera_height <= 1944:
            raise ValueError(
                "TENNIS_GATEWAY_CAMERA_HEIGHT must be within [240, 1944]"
            )
        if self.camera_width % 2 or self.camera_height % 2:
            raise ValueError("gateway camera dimensions must be even")
        if not 1.0 <= self.camera_fps <= 60.0:
            raise ValueError(
                "TENNIS_GATEWAY_CAMERA_FPS must be within [1, 60]"
            )
        if not 1.0 <= self.video_fps <= 30.0:
            raise ValueError("TENNIS_GATEWAY_VIDEO_FPS must be within [1, 30]")
        if not 40 <= self.jpeg_quality <= 95:
            raise ValueError("TENNIS_GATEWAY_JPEG_QUALITY must be within [40, 95]")
        if not 0 <= self.mode_gpio_pin <= 27:
            raise ValueError("TENNIS_MODE_GPIO_PIN must be within [0, 27]")
        if self.mode_gpio_pin in {14, 15}:
            raise ValueError("TENNIS_MODE_GPIO_PIN must not use UART GPIO14/15")
        pins = (self.obstacle_trigger_pin, self.obstacle_echo_pin)
        if any(pin < 0 or pin > 27 or pin in {14, 15} for pin in pins):
            raise ValueError("obstacle pins must be BCM 0..27 and not UART 14/15")
        if len({self.mode_gpio_pin, *pins}) != 3:
            raise ValueError("obstacle pins must differ from each other and task GPIO")
        if not 0 < self.obstacle_enter_cm < self.obstacle_clear_cm <= 600:
            raise ValueError("obstacle thresholds must satisfy 0 < enter < clear <= 600 cm")
        if not 0 <= self.pickup_sensor_pin <= 27 or self.pickup_sensor_pin in {14, 15}:
            raise ValueError("pickup sensor pin must be BCM 0..27 and not UART 14/15")
        if self.pickup_sensor_enabled:
            if self.pickup_sensor_pin in {self.mode_gpio_pin, *pins}:
                raise ValueError("pickup sensor must not share task/ultrasonic GPIO pins")
            if not self.mode_gpio_enabled:
                raise ValueError("pickup sensor feedback requires TENNIS_MODE_GPIO_ENABLE=1")
        if not 0.005 <= self.pickup_sensor_debounce_seconds <= 0.2:
            raise ValueError("pickup sensor debounce must be within [0.005, 0.2] seconds")
        if not 0.5 <= self.pickup_sensor_timeout_seconds <= 5.0:
            raise ValueError("pickup sensor timeout must be within [0.5, 5] seconds")


class LatestJpegFrame:
    """Single-slot frame buffer; slow clients always skip to the latest frame."""

    def __init__(self) -> None:
        self._condition = Condition()
        self._sequence = 0
        self._jpeg: bytes | None = None
        self._captured_at = 0.0
        self._closed = False

    def publish(self, jpeg: bytes, captured_at: float) -> int:
        if not jpeg:
            raise ValueError("jpeg frame cannot be empty")
        with self._condition:
            if self._closed:
                return self._sequence
            self._sequence += 1
            self._jpeg = bytes(jpeg)
            self._captured_at = captured_at
            self._condition.notify_all()
            return self._sequence

    def wait_after(
        self,
        sequence: int,
        timeout: float = 1.0,
    ) -> tuple[int, bytes, float] | None:
        with self._condition:
            self._condition.wait_for(
                lambda: self._closed or (self._jpeg is not None and self._sequence > sequence),
                timeout=max(0.0, timeout),
            )
            if self._closed or self._sequence <= sequence or self._jpeg is None:
                return None
            return self._sequence, self._jpeg, self._captured_at

    def discard(self) -> None:
        with self._condition:
            self._jpeg = None

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()


@dataclass(frozen=True)
class TrackingObservation:
    position: str = "LOST"
    area_ratio: float = 0.0
    target_x: float | None = None
    target_bottom: float | None = None
    bottom_exit_loss: bool = False
    captured_at: float = 0.0
    valid: bool = False
    candidate_visible: bool = False


class RobotRuntime:
    MOTOR_PERIOD_SECONDS = 0.02
    MAX_OBSERVATION_AGE_SECONDS = 0.50

    def __init__(
        self,
        core: RobotGatewayCore,
        settings: RuntimeSettings | None = None,
        project_folder: Path | None = None,
    ) -> None:
        self.core = core
        self.settings = settings or RuntimeSettings.from_environment()
        self.settings.validate()
        self.project_folder = project_folder or Path(__file__).resolve().parent.parent
        self.frames = LatestJpegFrame()
        self._stop_event = Event()
        self._threads: list[Thread] = []
        self._observation_lock = Lock()
        self._observation = TrackingObservation()
        self._obstacle_sampler = (
            UltrasonicSampler(
                self.settings.obstacle_trigger_pin,
                self.settings.obstacle_echo_pin,
            ) if self.settings.obstacle_enabled else None
        )
        self._obstacle_guard = ObstacleGuard(
            self.settings.obstacle_enter_cm,
            self.settings.obstacle_clear_cm,
        )
        self._pickup_sampler = (InfraredSampler(
            self.settings.pickup_sensor_pin, self.settings.pickup_sensor_debounce_seconds,
        ) if self.settings.pickup_sensor_enabled else None)
        self._pickup_feedback = PickupFeedback(self.settings.pickup_sensor_timeout_seconds)

        self.core.configure_runtime(
            video_available=self.settings.camera_enabled,
            motor_output_enabled=self.settings.motor_output_enabled,
            mode_gpio_enabled=self.settings.mode_gpio_enabled,
            mode_gpio_pin=self.settings.mode_gpio_pin,
            pickup_sensor_enabled=self.settings.pickup_sensor_enabled,
            pickup_sensor_pin=self.settings.pickup_sensor_pin,
            boot_mode=self.settings.boot_mode,
        )

    def start(self) -> None:
        if self._threads:
            return
        self._stop_event.clear()
        if self.settings.gyro_enabled:
            worker = Thread(target=sample_gyro, args=(self.core, self._stop_event),
                            name="tennis-gyro", daemon=True)
            self._threads.append(worker)
            worker.start()
        if self._obstacle_sampler is not None:
            self._obstacle_sampler.start()
        if self._pickup_sampler is not None:
            self._pickup_sampler.start()
        if self.settings.mode_gpio_enabled:
            mode_gpio_thread = Thread(
                target=self._mode_gpio_loop,
                name="tennis-task-mode-gpio",
                daemon=True,
            )
            self._threads.append(mode_gpio_thread)
            mode_gpio_thread.start()

        motor_thread = Thread(
            target=self._motor_loop,
            name="tennis-motor-runtime",
            daemon=True,
        )
        self._threads.append(motor_thread)
        motor_thread.start()

        if self.settings.camera_enabled:
            vision_thread = Thread(
                target=self._vision_loop,
                name="tennis-vision-runtime",
                daemon=True,
            )
            self._threads.append(vision_thread)
            vision_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self.frames.close()
        for thread in self._threads:
            thread.join(timeout=4.0)
        self._threads.clear()
        if self._obstacle_sampler is not None:
            self._obstacle_sampler.close()
        if self._pickup_sampler is not None:
            self._pickup_sampler.close()

    def _cancel_pickup_feedback(self) -> None:
        self._pickup_feedback.reset()
        self.core.cancel_pickup_feedback()

    def _feedback_check(self, controller, sample: InfraredSample, now: float,
                        *, manual: bool = False) -> str | None:
        """Return a stopping phase, or None to allow the existing arbitration."""
        active = self._pickup_feedback.started_at is not None
        if active:
            result = self._pickup_feedback.step(sample, now)
        elif manual:
            result = self._pickup_feedback.begin(sample, now)
        else:
            result = ("IDLE" if PickupFeedback.healthy(sample, now) and sample.level == 0
                      else "SENSOR_ERROR" if not PickupFeedback.healthy(sample, now)
                      else "SENSOR_BLOCKED")
        if result == "TRIGGERED":
            controller.continue_pickup_after_trigger(self._pickup_feedback.POST_TRIGGER_SECONDS)
            self.core.update_pickup_sensor(online=True, level=sample.level, result="SETTLING")
            print(f"PICKUP FEEDBACK: TRIGGERED hold={self._pickup_feedback.POST_TRIGGER_SECONDS:.3f}s")
            return None
        if result in {"IDLE", "WAITING", "SETTLING"}:
            if manual and not active:
                self.core.update_pickup_sensor(online=True, level=sample.level, result="WAITING")
            return None
        if active or manual:
            controller.finish_pickup()
            result = self.core.finish_pickup_feedback(result)
            self._pickup_feedback.reset()
            print(f"PICKUP FEEDBACK: {result}")
        else:
            controller.wait_for_pickup_sensor()
        return f"PICKUP {result}"

    def wait_for_frame(
        self,
        sequence: int,
        timeout: float = 1.0,
    ) -> tuple[int, bytes, float] | None:
        return self.frames.wait_after(sequence, timeout)

    def _set_observation(self, observation: TrackingObservation) -> None:
        with self._observation_lock:
            self._observation = observation

    def _get_observation(self) -> TrackingObservation:
        with self._observation_lock:
            return self._observation

    def _write_mode_gpio(self, level: int) -> None:
        pin = self.settings.mode_gpio_pin
        level_flag = "dh" if level else "dl"
        result = subprocess.run(
            ["/usr/bin/pinctrl", "set", str(pin), "op", "pn", level_flag],
            check=False,
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise RuntimeError(
                f"pinctrl exited {result.returncode}"
                + (f": {detail}" if detail else "")
            )

    def _mode_gpio_loop(self) -> None:
        current_level: int | None = None
        while not self._stop_event.is_set():
            snapshot = self.core.control_snapshot()
            target_mode = snapshot["task_mode"]
            desired_level = 1 if target_mode is TaskMode.PICKUP else 0
            if desired_level != current_level:
                try:
                    self._write_mode_gpio(desired_level)
                except Exception as exc:
                    self.core.update_mode_gpio(
                        online=False,
                        level=current_level,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    self._stop_event.wait(1.0)
                    continue
                current_level = desired_level
                self.core.update_mode_gpio(
                    online=True,
                    level=current_level,
                )
            self._stop_event.wait(0.05)

        try:
            self._write_mode_gpio(0)
            self.core.update_mode_gpio(online=False, level=0)
        except Exception as exc:
            self.core.update_mode_gpio(
                online=False,
                level=None,
                error=f"shutdown low failed: {type(exc).__name__}: {exc}",
            )

    def _vision_loop(self) -> None:
        while not self._stop_event.is_set():
            self._camera_session()
            self._stop_event.wait(2.0)

    def _camera_session(self) -> None:
        camera = None
        try:
            import cv2

            from tennis_ball_rpi import (
                DIGITAL_ZOOM,
                DISPLAY_MAX_SIZE,
                FILTER_CONFIG,
                MultiBallTracker,
                TargetConfirmation,
                apply_center_zoom,
                build_runner_context,
                prepare_inference,
                process_bounding_boxes,
                process_classification,
                resize_for_display,
            )

            camera = open_csi_camera()
            configure_camera(camera, self.settings.camera_width, self.settings.camera_height,
                             self.settings.camera_fps)
            camera.start()
            time.sleep(1.0)

            target_confirmation = TargetConfirmation(
                FILTER_CONFIG.confirm_frames,
                FILTER_CONFIG.confirm_max_jump,
            )
            target_tracker = MultiBallTracker()
            runner_context = build_runner_context(self.project_folder)
            previous_frame_at = time.perf_counter()
            last_video_at = 0.0
            last_vision_status = None
            minimum_video_period = 1.0 / self.settings.video_fps

            with runner_context as runner:
                model_info = runner.init()
                parameters = model_info["model_parameters"]
                labels = parameters.get("labels", [])
                model_width = int(parameters["image_input_width"])
                model_height = int(parameters["image_input_height"])

                while not self._stop_event.is_set():
                    captured_at = time.monotonic()
                    frame_bgr = capture_frame(camera)
                    frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
                    inference_rgb = apply_center_zoom(frame_rgb, DIGITAL_ZOOM)
                    square_layout = None
                    if self.core.control_snapshot()["mode"] is GatewayMode.RETURNING:
                        preview_rgb = inference_rgb
                        result = {}
                        if last_vision_status != "NO_TARGET_GEOMETRY":
                            target_tracker = MultiBallTracker()
                    else:
                        features, preview_rgb = prepare_inference(runner, inference_rgb)
                        if preview_rgb is not inference_rgb:
                            square_layout = camera_video_layout(
                                inference_rgb.shape[1], inference_rgb.shape[0], DISPLAY_MAX_SIZE,
                            )
                        result = runner.classify(features)
                    result_data = result.get("result", {})

                    if "bounding_boxes" in result_data:
                        display, position, area_ratio, target_x, details = (
                            process_bounding_boxes(
                                result,
                                preview_rgb,
                                model_width,
                                model_height,
                                target_confirmation,
                                target_tracker,
                                log_events=False,
                            )
                        )
                    elif "classification" in result_data:
                        target_confirmation.reset()
                        display = process_classification(result, labels, preview_rgb)
                        position, area_ratio, target_x = "LOST", 0.0, None
                        details = {
                            "detected": False,
                            "confidence": 0.0,
                            "ball_x": None,
                            "ball_y": None,
                            "ball_width": None,
                            "ball_height": None,
                            "bottom_exit_loss": False,
                        }
                    else:
                        target_confirmation.reset()
                        display_bgr = cv2.cvtColor(preview_rgb, cv2.COLOR_RGB2BGR)
                        display, _ = resize_for_display(display_bgr)
                        position, area_ratio, target_x = "LOST", 0.0, None
                        details = {
                            "detected": False,
                            "confidence": 0.0,
                            "ball_x": None,
                            "ball_y": None,
                            "ball_width": None,
                            "ball_height": None,
                            "bottom_exit_loss": False,
                        }

                    now = time.perf_counter()
                    elapsed = now - previous_frame_at
                    previous_frame_at = now
                    fps = 1.0 / elapsed if elapsed > 0 else 0.0
                    inference_ms = float(
                        result.get("timing", {}).get("classification", 0.0)
                    )

                    target_bottom = (
                        min(1.0, details["ball_y"] + details["ball_height"] / 2)
                        if details["detected"] else None
                    )
                    vision_status = details.get("vision_status", "NO_TARGET_GEOMETRY")
                    if vision_status != last_vision_status:
                        print(
                            f"VISION STATE: {vision_status} x={target_x} "
                            f"bottom={target_bottom} area={area_ratio:.4f} "
                            f"loss_ok={details['bottom_exit_loss']}"
                        )
                        last_vision_status = vision_status
                    self._set_observation(TrackingObservation(
                        position=position,
                        area_ratio=area_ratio,
                        target_x=target_x,
                        target_bottom=target_bottom,
                        bottom_exit_loss=details["bottom_exit_loss"],
                        captured_at=captured_at,
                        valid=True,
                        candidate_visible=bool(details.get("candidate_visible", False)),
                    ))
                    self.core.update_perception(
                        detected=bool(details["detected"]),
                        confidence=float(details["confidence"]),
                        ball_x=details["ball_x"],
                        ball_y=details["ball_y"],
                        ball_width=details["ball_width"],
                        ball_height=details["ball_height"],
                        camera_fps=fps,
                        inference_ms=inference_ms,
                        video_inference_region=(square_layout["region"] if square_layout else
                                                {"x": 0, "y": 0, "width": 1, "height": 1}),
                    )

                    if now - last_video_at >= minimum_video_period:
                        video_display = display
                        if square_layout:
                            video_display = compose_camera_video(inference_rgb, display, cv2, square_layout)
                        self._draw_gateway_status(video_display, cv2)
                        encoded, jpeg = cv2.imencode(
                            ".jpg",
                            video_display,
                            [cv2.IMWRITE_JPEG_QUALITY, self.settings.jpeg_quality],
                        )
                        if not encoded:
                            raise RuntimeError("OpenCV JPEG encoding failed")
                        self.frames.publish(jpeg.tobytes(), captured_at)
                        last_video_at = now

        except Exception as exc:
            message = f"camera runtime: {type(exc).__name__}: {exc}"
            self._set_observation(TrackingObservation())
            self.frames.discard()
            self.core.report_runtime_error(message, camera_failed=True)
            print(message)
        finally:
            if camera is not None:
                try:
                    camera.close()
                except Exception as exc:
                    print(f"Camera close failed: {exc}")

    def _draw_gateway_status(self, display, cv2) -> None:
        snapshot = self.core.control_snapshot()
        mode = snapshot["mode"].value
        motion = snapshot["motion"].value
        cv2.putText(
            display,
            f"MODE: {mode}  MOTION: {motion}",
            (15, max(25, display.shape[0] - 15)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (255, 255, 0),
            2,
        )

    def _motor_loop(self) -> None:
        controller = None
        try:
            from zmotord_uart import Motion, MotorController

            controller = MotorController.from_environment()
            output_online = bool(controller.config.enabled)
            self.core.update_runtime_motion(
                GatewayMotion.STOP,
                search_phase="READY",
                motor_online=output_online,
                uart_online=output_online,
            )

            motion_map = {
                GatewayMotion.STOP: Motion.STOP,
                GatewayMotion.FORWARD: Motion.FORWARD,
                GatewayMotion.REVERSE: Motion.REVERSE,
                GatewayMotion.TURN_LEFT: Motion.TURN_LEFT,
                GatewayMotion.TURN_RIGHT: Motion.TURN_RIGHT,
            }
            gateway_map = {value: key for key, value in motion_map.items()}
            obstacle_resume_after = 0.0
            previous_mode = None

            while not self._stop_event.is_set():
                self.core.tick()
                data = controller.read_available()
                if data:
                    self.core.update_uwb(data)
                snapshot = self.core.control_snapshot()
                mode = snapshot["mode"]
                observation = self._get_observation()
                now = time.monotonic()
                sensor = self._pickup_sampler.snapshot() if self._pickup_sampler is not None else None
                if sensor is not None:
                    online = PickupFeedback.healthy(sensor, now)
                    self.core.update_pickup_sensor(
                        online=online, level=sensor.level,
                        error=sensor.error if online or sensor.error else "STALE_SAMPLE",
                    )
                if mode is not GatewayMode.AUTO and snapshot["task_mode"] is not TaskMode.PICKUP:
                    self._cancel_pickup_feedback()

                if mode is GatewayMode.RETURNING or snapshot.get("departing"):
                    obstacle = self._obstacle_sampler.snapshot() if self._obstacle_sampler else None
                    blocked = (not observation.valid or now - observation.captured_at > self.MAX_OBSERVATION_AGE_SECONDS
                               or (obstacle is not None and (obstacle.error or obstacle.distance_cm is None
                                   or now - obstacle.captured_at > .5
                                   or obstacle.distance_cm <= self.settings.obstacle_enter_cm)))

                if snapshot["emergency_stop"]:
                    self._cancel_pickup_feedback()
                    self._obstacle_guard.reset()
                    actual = Motion.STOP
                    controller.stop()
                    search_phase = "EMERGENCY_STOP"
                elif mode is GatewayMode.RETURNING:
                    if previous_mode is not GatewayMode.RETURNING:
                        controller.stop(force=True)
                    motion = Motion(self.core.home_motion(blocked))
                    actual = controller.drive_home(motion, Station.PULSE_MS)
                    search_phase = "RETURN TO BASE"
                elif snapshot.get("departing") and mode is GatewayMode.AUTO:
                    step = self.core.departure_step(blocked)
                    search_phase = "离站倒车"
                    if step == "START":
                        actual = controller.reverse_from_station()
                    elif step == "HOLD":
                        actual = Motion.REVERSE
                    elif step == "SEARCH":
                        actual = controller.search_after_departure()
                        search_phase = controller.search_status
                    else:
                        controller.stop()
                        actual = Motion.STOP
                        search_phase = "离站已停止"
                elif mode is GatewayMode.AUTO:
                    observation_age = time.monotonic() - observation.captured_at
                    if not observation.valid or observation_age > self.MAX_OBSERVATION_AGE_SECONDS:
                        self._cancel_pickup_feedback()
                        self._obstacle_guard.interrupt(time.monotonic())
                        actual = Motion.STOP
                        controller.stop()
                        search_phase = "CAMERA_WAIT"
                    else:
                        obstacle_action, obstacle_phase = (
                            self._obstacle_guard.step(
                                self._obstacle_sampler.snapshot(), time.monotonic()
                            ) if self._obstacle_sampler is not None else ("NORMAL", "")
                        )
                        if obstacle_action != "NORMAL" or observation.captured_at <= obstacle_resume_after:
                            self._cancel_pickup_feedback()
                        if obstacle_action == "STOP":
                            actual = Motion.STOP
                            controller.stop()
                            search_phase = obstacle_phase
                        elif obstacle_action == "CLEAR":
                            actual = Motion.STOP
                            controller.stop(force=True)
                            obstacle_resume_after = time.monotonic()
                            search_phase = obstacle_phase
                        elif obstacle_action == "TURN_START":
                            actual = controller.drive_obstacle_turn(
                                int(self._obstacle_guard.TURN_SECONDS * 1000)
                            )
                            search_phase = obstacle_phase
                        elif obstacle_action == "TURN_HOLD":
                            actual = Motion.TURN_LEFT
                            search_phase = obstacle_phase
                        elif observation.captured_at <= obstacle_resume_after:
                            actual = Motion.STOP
                            controller.stop()
                            search_phase = "OBSTACLE VISION WAIT"
                        else:
                            feedback_phase = (self._feedback_check(controller, sensor, now)
                                              if sensor is not None else None)
                            if feedback_phase is not None:
                                actual, search_phase = Motion.STOP, feedback_phase
                            else:
                                actual = controller.update(
                                    "CENTER" if observation.area_ratio >= 1.0 else observation.position,
                                    observation.area_ratio,
                                    0.5 if observation.area_ratio >= 1.0 else observation.target_x,
                                    None if observation.area_ratio >= 1.0 else observation.target_bottom,
                                    observation.bottom_exit_loss,
                                    observation.captured_at,
                                    candidate_visible=observation.candidate_visible,
                                )
                                if (sensor is not None and controller.pickup_active
                                        and self._pickup_feedback.started_at is None):
                                    self._pickup_feedback.begin(sensor, now)
                                    controller.wait_for_pickup_feedback(self.settings.pickup_sensor_timeout_seconds)
                                    self.core.update_pickup_sensor(online=True, level=sensor.level, result="WAITING")
                                search_phase = (
                                    "TOO_CLOSE" if observation.area_ratio >= 1.0
                                    and not controller.pickup_active else controller.search_status
                                )
                elif mode is GatewayMode.MANUAL:
                    self._obstacle_guard.reset()
                    feedback_phase = (self._feedback_check(controller, sensor, now, manual=True)
                                      if sensor is not None and snapshot["task_mode"] is TaskMode.PICKUP else None)
                    if feedback_phase is not None:
                        actual, search_phase = Motion.STOP, feedback_phase
                    else:
                        actual = controller.drive_manual(
                            motion_map[snapshot["motion"]],
                            float(snapshot["manual_speed"]),
                        )
                        search_phase = "MANUAL"
                else:
                    self._obstacle_guard.reset()
                    actual = Motion.STOP
                    controller.stop()
                    search_phase = mode.value
                    if (mode is GatewayMode.PAUSED and sensor is not None
                            and snapshot["task_mode"] is TaskMode.PICKUP):
                        feedback_phase = self._feedback_check(controller, sensor, now, manual=True)
                        search_phase = feedback_phase or "PICKUP SENSOR WAIT"

                previous_mode = mode
                self.core.update_runtime_motion(
                    gateway_map[actual],
                    search_phase=search_phase,
                    motor_online=output_online,
                    uart_online=output_online,
                    auto_pickup=(
                        mode is GatewayMode.AUTO
                        and controller.pickup_active
                    ),
                )
                self._stop_event.wait(self.MOTOR_PERIOD_SECONDS)

        except Exception as exc:
            self.core.report_runtime_error(
                f"motor runtime: {type(exc).__name__}: {exc}",
            )
        finally:
            self._cancel_pickup_feedback()
            if controller is not None:
                try:
                    controller.close()
                except Exception:
                    pass
            self.core.update_runtime_motion(
                GatewayMotion.STOP,
                search_phase="STOPPED" if self._stop_event.is_set() else "MOTOR_ERROR",
                motor_online=False,
                uart_online=False,
            )
