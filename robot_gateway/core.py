"""Thread-safe safety and mode-arbitration core for the robot gateway.

Hardware access remains outside this module. The network event loop and the
camera/motor worker threads exchange only validated state through this core.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import secrets
from threading import RLock
import time
from typing import Any, Callable

from .gyro import MAX_GAP, RelativeHeading
from .homing import Station
from .protocol import ClientEnvelope


class GatewayMode(str, Enum):
    RETURNING = "RETURNING"
    AUTO = "AUTO"
    MANUAL = "MANUAL"
    PAUSED = "PAUSED"
    MANUAL_LOST = "MANUAL_LOST"
    EMERGENCY_STOP = "EMERGENCY_STOP"


class GatewayMotion(str, Enum):
    STOP = "STOP"
    FORWARD = "FORWARD"
    REVERSE = "REVERSE"
    TURN_LEFT = "TURN_LEFT"
    TURN_RIGHT = "TURN_RIGHT"


class TaskMode(str, Enum):
    TRACKING = "TRACKING"
    PICKUP = "PICKUP"


@dataclass
class ClientSession:
    terminal_id: str
    name: str
    last_sequence: int


@dataclass
class ControlLease:
    terminal_id: str
    lease_id: str
    last_heartbeat: float


@dataclass
class GatewayState:
    mode: GatewayMode = GatewayMode.AUTO
    task_mode: TaskMode = TaskMode.TRACKING
    motion: GatewayMotion = GatewayMotion.STOP
    emergency_stop: bool = False
    controller_name: str = "无人接管"
    ball_detected: bool = False
    confidence: float = 0.0
    ball_x: float | None = None
    ball_y: float | None = None
    ball_width: float | None = None
    ball_height: float | None = None
    video_inference_region: dict[str, float] | None = None
    search_phase: str = "STARTING"
    camera_fps: float = 0.0
    inference_ms: float = 0.0
    latency_ms: float | None = None
    camera_online: bool = False
    video_available: bool = False
    motor_online: bool = False
    uart_online: bool = False
    motor_output_enabled: bool = False
    camera_error: str | None = None
    runtime_error: str | None = None
    manual_speed: float = 0.0
    mode_gpio_enabled: bool = False
    mode_gpio_pin: int = 17
    mode_gpio_online: bool = False
    mode_gpio_level: int | None = None
    mode_gpio_error: str | None = None
    pickup_sensor_enabled: bool = False
    pickup_sensor_pin: int = 4
    pickup_sensor_online: bool = False
    pickup_sensor_level: int | None = None
    pickup_sensor_error: str | None = None
    pickup_result: str = "DISABLED"

    def telemetry(self, connected_clients: int) -> dict[str, Any]:
        return {
            "mode": self.mode.value,
            "taskMode": self.task_mode.value,
            "motion": self.motion.value,
            "emergencyStop": self.emergency_stop,
            "controllerName": self.controller_name,
            "ballDetected": self.ball_detected,
            "confidence": self.confidence,
            "ballX": self.ball_x,
            "ballY": self.ball_y,
            "ballWidth": self.ball_width,
            "ballHeight": self.ball_height,
            # ball* is relative to the inference region within the transmitted image.
            "videoInferenceRegion": (
                dict(self.video_inference_region) if self.video_inference_region else None
            ),
            "searchPhase": self.search_phase,
            "cameraFps": self.camera_fps,
            "inferenceMs": self.inference_ms,
            "latencyMs": self.latency_ms,
            "cameraOnline": self.camera_online,
            "videoReady": self.video_available and self.camera_online,
            "motorOnline": self.motor_online,
            "uartOnline": self.uart_online,
            "motorOutputEnabled": self.motor_output_enabled,
            "runtimeError": self.runtime_error or self.camera_error,
            "cameraError": self.camera_error,
            "connectedClients": connected_clients,
            "gatewayDryRun": not self.motor_output_enabled,
            "modeGpioEnabled": self.mode_gpio_enabled,
            "modeGpioPin": self.mode_gpio_pin,
            "modeGpioOnline": self.mode_gpio_online,
            "modeGpioLevel": self.mode_gpio_level,
            "modeGpioError": self.mode_gpio_error,
            "pickupSensorEnabled": self.pickup_sensor_enabled,
            "pickupSensorPin": self.pickup_sensor_pin,
            "pickupSensorOnline": self.pickup_sensor_online,
            "pickupSensorLevel": self.pickup_sensor_level,
            "pickupSensorError": self.pickup_sensor_error,
            "pickupResult": self.pickup_result,
        }


@dataclass(frozen=True)
class CoreResult:
    replies: tuple[tuple[str, dict[str, Any]], ...] = field(default_factory=tuple)
    state_changed: bool = False


class RobotGatewayCore:
    LEASE_TIMEOUT_SECONDS = 0.60
    SUPPORTED_MANUAL_MOTIONS = {
        GatewayMotion.STOP.value,
        GatewayMotion.FORWARD.value,
        GatewayMotion.REVERSE.value,
        GatewayMotion.TURN_LEFT.value,
        GatewayMotion.TURN_RIGHT.value,
    }

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.gyro = RelativeHeading()
        self.station = Station()
        self.home_wait_until = 0.
        self.initializing_home = False
        self.departure = None
        self.departure_end = 0.
        self.state = GatewayState()
        self.sessions: dict[str, ClientSession] = {}
        self.lease: ControlLease | None = None
        self._lock = RLock()

    def open_session(
        self,
        terminal_id: str,
        terminal_name: str,
        first_sequence: int,
    ) -> dict[str, Any]:
        with self._lock:
            self.sessions[terminal_id] = ClientSession(
                terminal_id=terminal_id,
                name=terminal_name[:80] or "未命名终端",
                last_sequence=first_sequence,
            )
            return {
                "robotName": "Tennis Rover",
                "protocolVersion": 1,
                "gatewayDryRun": not self.state.motor_output_enabled,
                "videoReady": self.state.video_available and self.state.camera_online,
                "motorOutputEnabled": self.state.motor_output_enabled,
                "supportedModes": ["AUTO", "MANUAL", "PAUSED"],
                "supportedTaskModes": ["TRACKING", "PICKUP"],
                "supportedManualMotions": sorted(self.SUPPORTED_MANUAL_MOTIONS),
            }

    def disconnect(self, terminal_id: str) -> bool:
        with self._lock:
            self.sessions.pop(terminal_id, None)
            if self.lease is None or self.lease.terminal_id != terminal_id:
                return False
            manual_was_active = self.state.mode is GatewayMode.MANUAL
            self._release_lease()
            if manual_was_active:
                self.state.mode = GatewayMode.MANUAL_LOST
                self._force_stop()
                self.state.task_mode = TaskMode.TRACKING
            return True

    def handle(self, envelope: ClientEnvelope) -> CoreResult:
        with self._lock:
            session = self.sessions.get(envelope.terminal_id)
            if session is None:
                return self._rejected("SESSION_NOT_ESTABLISHED")
            if envelope.sequence <= session.last_sequence:
                return self._rejected("STALE_SEQUENCE")
            session.last_sequence = envelope.sequence

            handlers = {
                "gyro.calibrate": self._handle_gyro_calibrate,
                "home.command": self._handle_home,
                "control.request": self._handle_control_request,
                "control.release": self._handle_control_release,
                "control.heartbeat": self._handle_heartbeat,
                "mode.set": self._handle_mode_set,
                "task_mode.set": self._handle_task_mode_set,
                "control.command": self._handle_control_command,
                "safety.estop": self._handle_estop,
                "video.request": self._handle_video_request,
            }
            handler = handlers.get(envelope.type)
            if handler is None:
                return self._rejected("UNSUPPORTED_MESSAGE_TYPE")
            return handler(session, envelope.payload)

    def tick(self) -> bool:
        with self._lock:
            if self.lease is None:
                return False
            if self.clock() - self.lease.last_heartbeat <= self.LEASE_TIMEOUT_SECONDS:
                return False

            manual_was_active = self.state.mode is GatewayMode.MANUAL
            self._release_lease()
            if manual_was_active:
                self.state.mode = GatewayMode.MANUAL_LOST
                self._force_stop()
                self.state.task_mode = TaskMode.TRACKING
            return True

    def telemetry(self) -> dict[str, Any]:
        with self._lock:
            now = self.clock()
            gyro = self.gyro.telemetry(now)
            return (self.state.telemetry(len(self.sessions)) | gyro
                    | self.station.telemetry(now, gyro["relativeHeadingDeg"]))

    def control_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "mode": self.state.mode,
                "departing": self.departure in ("pending", "reversing"),
                "motion": self.state.motion,
                "manual_speed": self.state.manual_speed,
                "emergency_stop": self.state.emergency_stop,
                "task_mode": self.state.task_mode,
            }

    def configure_runtime(
        self,
        *,
        video_available: bool,
        motor_output_enabled: bool,
        mode_gpio_enabled: bool = False,
        mode_gpio_pin: int = 17,
        pickup_sensor_enabled: bool = False,
        pickup_sensor_pin: int = 4,
        boot_mode: GatewayMode | None = None,
    ) -> None:
        with self._lock:
            self.state.video_available = video_available
            self.state.motor_output_enabled = motor_output_enabled
            self.state.mode_gpio_enabled = mode_gpio_enabled
            self.state.mode_gpio_pin = mode_gpio_pin
            self.state.pickup_sensor_enabled = pickup_sensor_enabled
            self.state.pickup_sensor_pin = pickup_sensor_pin
            self.state.pickup_result = "IDLE" if pickup_sensor_enabled else "DISABLED"
            self.state.task_mode = TaskMode.TRACKING
            if boot_mode is not None:
                self.state.mode = boot_mode
                self._force_stop()
            self.state.search_phase = "INITIALIZING"

    def update_perception(
        self,
        *,
        detected: bool,
        confidence: float,
        ball_x: float | None,
        ball_y: float | None,
        ball_width: float | None,
        ball_height: float | None,
        camera_fps: float,
        inference_ms: float,
        camera_online: bool = True,
        video_inference_region: dict[str, float] | None = None,
    ) -> None:
        with self._lock:
            self.state.ball_detected = detected
            self.state.confidence = confidence
            self.state.ball_x = ball_x
            self.state.ball_y = ball_y
            self.state.ball_width = ball_width
            self.state.ball_height = ball_height
            self.state.video_inference_region = (
                dict(video_inference_region) if video_inference_region else None
            )
            self.state.camera_fps = camera_fps
            self.state.inference_ms = inference_ms
            self.state.camera_online = camera_online
            if camera_online:
                self.state.camera_error = None

    def update_runtime_motion(
        self,
        motion: GatewayMotion,
        *,
        search_phase: str,
        motor_online: bool,
        uart_online: bool,
        auto_pickup: bool = False,
    ) -> None:
        with self._lock:
            self.state.motion = motion
            self.state.search_phase = search_phase
            self.state.motor_online = motor_online
            self.state.uart_online = uart_online
            if self.state.mode is GatewayMode.AUTO:
                self.state.task_mode = (
                    TaskMode.PICKUP
                    if auto_pickup
                    and motion in (GatewayMotion.FORWARD, GatewayMotion.STOP)
                    and self.state.motor_output_enabled
                    and motor_online
                    and uart_online
                    and self.state.camera_online
                    and self.state.runtime_error is None
                    and not self.state.emergency_stop
                    else TaskMode.TRACKING
                )

    def update_mode_gpio(
        self,
        *,
        online: bool,
        level: int | None,
        error: str | None = None,
    ) -> None:
        with self._lock:
            self.state.mode_gpio_online = online
            self.state.mode_gpio_level = level
            self.state.mode_gpio_error = error[:300] if error else None

    def update_pickup_sensor(self, *, online: bool, level: int | None,
                             error: str | None = None, result: str | None = None) -> None:
        with self._lock:
            self.state.pickup_sensor_online = online
            self.state.pickup_sensor_level = level
            self.state.pickup_sensor_error = error[:300] if error else None
            if result is not None:
                self.state.pickup_result = result

    def finish_pickup_feedback(self, result: str) -> str:
        with self._lock:
            if self.state.mode is GatewayMode.RETURNING:
                return "CANCELLED"
            if (self.state.emergency_stop or self.state.runtime_error is not None
                    or self.state.task_mode is not TaskMode.PICKUP):
                result = "CANCELLED"  # A concurrent safety/mode change wins too.
            self.state.pickup_result = result
            self.state.task_mode = TaskMode.TRACKING
            self._force_stop()
            if ((result in {"SENSOR_ERROR", "SENSOR_BLOCKED"}
                 and self.state.mode in {GatewayMode.AUTO, GatewayMode.MANUAL})
                    or (result == "TIMEOUT" and self.state.mode is GatewayMode.MANUAL)):
                self.state.mode = GatewayMode.PAUSED
            return result

    def cancel_pickup_feedback(self) -> None:
        with self._lock:
            if self.state.pickup_result in {"WAITING", "SETTLING"}:
                self.state.pickup_result = "CANCELLED"

    def report_runtime_error(self, message: str, *, camera_failed: bool = False) -> None:
        with self._lock:
            self._force_stop()
            self.state.task_mode = TaskMode.TRACKING
            if camera_failed:
                self.state.camera_error = message[:300]
                self.state.camera_online = False
                self.state.camera_fps = 0.0
                self.state.ball_detected = False
                self.state.confidence = 0.0
                self.state.ball_x = self.state.ball_y = None
                self.state.ball_width = self.state.ball_height = None
                if self.state.mode in {GatewayMode.AUTO, GatewayMode.MANUAL}:
                    self.state.mode = GatewayMode.PAUSED
            else:
                self.state.runtime_error = message[:300]
            self.state.search_phase = "RUNTIME_ERROR"

    def _parked_for_gyro(self):
        s = self.state
        return (s.mode is GatewayMode.PAUSED and s.motion is GatewayMotion.STOP
                and not s.emergency_stop and s.task_mode is TaskMode.TRACKING
                and not (s.mode_gpio_enabled and s.mode_gpio_level != 0))

    def update_gyro(self, sample, model=None, error=None, *, captured_at=None):
        with self._lock:
            self.tick()
            now = self.clock()
            calibrated = self.gyro.observe(sample, now if captured_at is None else captured_at,
                                           self._parked_for_gyro(), model, error)
            if self.initializing_home and not self.gyro.running:
                fix = self.station.fix(now)
                if calibrated and fix and self._home_ready() and self._parked_for_gyro() and self.lease:
                    self.station.initialize(fix, self.gyro.heading)
                    self.departure = "armed"
                else:
                    self.station.status = ("基站数据或车辆状态未就绪，请重新初始化"
                                           if calibrated else self.gyro.status)
                self.initializing_home = False
            if self.gyro.heading is None and self.station.reference is not None:
                self._clear_home_reference(self.gyro.status)

    def _clear_home_reference(self, reason="航向参考已改变，请重新初始化"):
        if self.departure == "armed":
            self.departure = None
        self._end_home(reason)
        self.station.reference = None
        self.station.status = reason

    def update_uwb(self, data):
        with self._lock:
            self.station.receive(data, self.clock())

    def _home_ready(self):
        s = self.state
        return (s.camera_online and not s.camera_error and not s.runtime_error and s.motor_online
                and s.uart_online and s.motor_output_enabled and not s.emergency_stop
                and s.task_mode is TaskMode.TRACKING and not self.gyro.running
                and (not s.mode_gpio_enabled or (s.mode_gpio_online and s.mode_gpio_level == 0)))

    def _end_home(self, reason):
        if self.state.mode is GatewayMode.RETURNING:
            self.station.stop(reason)
            self.state.mode = GatewayMode.PAUSED
            self.state.motion = GatewayMotion.STOP

    def _handle_home(self, session, payload):
        rejected = self._validate_lease(session, payload)
        if rejected:
            return rejected
        action = payload.get("action")
        if action == "cancel":
            self._end_home("返程已取消")
            return CoreResult(state_changed=True)
        if action == "start":
            if self.state.emergency_stop:
                return self._rejected("急停已锁定")
            if self.state.mode is GatewayMode.RETURNING:
                return CoreResult(state_changed=True)
            self._force_stop()
            self.cancel_pickup_feedback()
            self.state.task_mode = TaskMode.TRACKING
            if self.station.reference is None:
                self.state.mode = GatewayMode.PAUSED
                self.station.status = (self.gyro.status if self.gyro.heading is None and not self.gyro.auto_zero
                                       else "已停车，请先完成基站初始化")
                return self._rejected(self.station.status)
            self.home_wait_until = self.clock() + 3.
            self.station.status = "正在切换返程，等待收集装置关闭及有效定位"
            self.state.mode = GatewayMode.RETURNING
            return CoreResult(state_changed=True)
        if not self._parked_for_gyro() or not self._home_ready():
            return self._rejected("请先暂停、停车并切换至追踪模式")
        now = self.clock()
        heading = self.gyro.telemetry(now)["relativeHeadingDeg"]
        fix = self.station.fix(now)
        if action == "initialize":
            if fix is None or now - self.gyro.last_sample > MAX_GAP:
                return self._rejected("需要有效的基站数据及在线陀螺仪")
            self.station.reference = None
            self.departure = None
            self.station.status = "正在初始化，请保持静止"
            self.initializing_home = True
            self.gyro.start(now)
            return CoreResult(state_changed=True)
        if heading is None or fix is None:
            return self._rejected("需要稳定的基站数据和有效陀螺仪航向")
        if action == "init":
            self.station.initialize(fix, heading)
            self.departure = "armed"
        else:
            return self._rejected("请先完成基站初始化")
        return CoreResult(state_changed=True)

    def home_motion(self, blocked):
        with self._lock:
            self.tick()
            if self.state.mode is not GatewayMode.RETURNING:
                return "STOP"
            now = self.clock()
            heading = self.gyro.telemetry(now)["relativeHeadingDeg"]
            if not self.station.active:
                fix = self.station.fix(now)
                if not blocked and self.lease and self._home_ready() and heading is not None and fix:
                    self.station.start(now, fix[0])
                elif now < self.home_wait_until and not blocked and self.lease:
                    return "STOP"
                else:
                    self._end_home("返程未启动，检查定位、驱动及收集装置状态")
                    return "STOP"
            if blocked or not self._home_ready() or self.lease is None:
                self._end_home("返程条件中断，已停车")
                return "STOP"
            motion = self.station.step(now, heading)
            if not self.station.active:
                self._end_home(self.station.status)
            return motion

    def _handle_gyro_calibrate(self, session, payload):
        rejected = self._validate_lease(session, payload)
        if rejected is not None:
            return rejected
        if payload.get("active") is False:
            self._cancel_initialization("用户已取消")
            return CoreResult(state_changed=True)
        if payload.get("active") is not True:
            return self._rejected("INVALID_CALIBRATION_REQUEST")
        if self.gyro.running:
            return self._rejected("CALIBRATION_ACTIVE")
        if not self._parked_for_gyro():
            return self._rejected("CALIBRATION_REQUIRES_PAUSED_READY_VEHICLE")
        now = self.clock()
        if now - self.gyro.last_sample > MAX_GAP:
            return self._rejected("GYRO_OFFLINE")
        if self.station.reference is not None:
            self._clear_home_reference()
        self.gyro.start(now)
        return CoreResult(state_changed=True)

    def _handle_control_request(
        self,
        session: ClientSession,
        payload: dict[str, Any],
    ) -> CoreResult:
        self.tick()
        requested_name = payload.get("terminalName")
        if isinstance(requested_name, str) and requested_name.strip():
            session.name = requested_name.strip()[:80]
        if self.lease is not None and self.lease.terminal_id != session.terminal_id:
            holder = self.sessions.get(self.lease.terminal_id)
            return CoreResult((
                ("control.denied", {
                    "reason": "CONTROL_ALREADY_HELD",
                    "controllerName": holder.name if holder else "其他终端",
                }),
            ))

        if self.lease is None:
            self.lease = ControlLease(
                terminal_id=session.terminal_id,
                lease_id=secrets.token_urlsafe(18),
                last_heartbeat=self.clock(),
            )
        else:
            self.lease.last_heartbeat = self.clock()
        self.state.controller_name = session.name
        return CoreResult((
            ("control.granted", {
                "leaseId": self.lease.lease_id,
                "controllerName": session.name,
                "heartbeatIntervalMs": 250,
                "timeoutMs": int(self.LEASE_TIMEOUT_SECONDS * 1000),
            }),
        ), True)

    def _handle_control_release(
        self,
        session: ClientSession,
        payload: dict[str, Any],
    ) -> CoreResult:
        rejected = self._validate_lease(session, payload)
        if rejected is not None:
            return rejected
        if self.state.mode is GatewayMode.MANUAL or self.departure in ("pending", "reversing"):
            self.state.mode = GatewayMode.PAUSED
        self._force_stop()
        self.state.task_mode = TaskMode.TRACKING
        self._release_lease()
        return CoreResult((("control.released", {}),), True)

    def _handle_heartbeat(
        self,
        session: ClientSession,
        payload: dict[str, Any],
    ) -> CoreResult:
        rejected = self._validate_lease(session, payload)
        if rejected is not None:
            return rejected
        self.lease.last_heartbeat = self.clock()
        return CoreResult()

    def _handle_mode_set(
        self,
        session: ClientSession,
        payload: dict[str, Any],
    ) -> CoreResult:
        rejected = self._validate_lease(session, payload)
        if rejected is not None:
            return rejected
        if self.state.emergency_stop:
            return self._rejected("EMERGENCY_STOP_LATCHED")

        raw_mode = payload.get("mode")
        if self.state.mode is GatewayMode.RETURNING and raw_mode != "PAUSED":
            return self._rejected("请先取消返程")
        if self.gyro.running and raw_mode != "PAUSED":
            return self._rejected("CALIBRATION_ACTIVE")
        if self.state.camera_error and raw_mode in {"AUTO", "MANUAL"}:
            return self._rejected("CAMERA_OFFLINE")
        if raw_mode not in {"AUTO", "MANUAL", "PAUSED"}:
            return self._rejected("UNSUPPORTED_MODE")
        depart = self.departure == "armed" and raw_mode == "AUTO" and self._parked_for_gyro()
        self._force_stop()
        self.state.mode = GatewayMode(raw_mode)
        if depart:
            self.departure = "pending"
        self.state.task_mode = TaskMode.TRACKING
        self.lease.last_heartbeat = self.clock()
        return CoreResult((("mode.changed", {"mode": raw_mode}),), True)

    def departure_step(self, blocked):
        with self._lock:
            self.tick()
            if self.state.mode is not GatewayMode.AUTO or self.departure not in ("pending", "reversing"):
                return "STOP"
            if blocked or self.state.emergency_stop or self.lease is None:
                self._force_stop()
                self.state.mode = GatewayMode.PAUSED
                return "STOP"
            now = self.clock()
            if self.departure == "pending":
                self.departure = "reversing"
                self.departure_end = now + 1.
                return "START"
            if now < self.departure_end:
                return "HOLD"
            self.departure = None
            return "SEARCH"

    def _handle_control_command(
        self,
        session: ClientSession,
        payload: dict[str, Any],
    ) -> CoreResult:
        rejected = self._validate_lease(session, payload)
        if rejected is not None:
            return rejected
        if self.state.emergency_stop:
            return self._rejected("EMERGENCY_STOP_LATCHED")
        if self.state.mode is not GatewayMode.MANUAL:
            return self._rejected("MANUAL_MODE_REQUIRED")

        raw_motion = payload.get("direction")
        if raw_motion not in self.SUPPORTED_MANUAL_MOTIONS:
            return self._rejected("UNSUPPORTED_MOTION")

        speed = payload.get("speed", 0.0)
        if not isinstance(speed, (int, float)) or isinstance(speed, bool):
            return self._rejected("INVALID_SPEED")
        if not 0.0 <= float(speed) <= 1.0:
            return self._rejected("INVALID_SPEED")

        pressed = bool(payload.get("pressed", True))
        motion = GatewayMotion(raw_motion)
        if not pressed or motion is GatewayMotion.STOP:
            self._force_stop()
        else:
            self.state.motion = motion
            self.state.manual_speed = float(speed)
        self.lease.last_heartbeat = self.clock()
        return CoreResult(state_changed=True)

    def _handle_task_mode_set(
        self,
        session: ClientSession,
        payload: dict[str, Any],
    ) -> CoreResult:
        rejected = self._validate_lease(session, payload)
        if rejected is not None:
            return rejected
        if self.state.emergency_stop:
            return self._rejected("EMERGENCY_STOP_LATCHED")
        if not self.state.mode_gpio_enabled:
            return self._rejected("MODE_GPIO_DISABLED")
        if self.state.mode is GatewayMode.RETURNING:
            return self._rejected("请先取消返程")
        if self.state.mode is GatewayMode.AUTO:
            return self._rejected("AUTO_TASK_MODE_MANAGED")

        if self.gyro.running:
            return self._rejected("CALIBRATION_ACTIVE")
        raw_mode = payload.get("taskMode")
        if raw_mode not in {TaskMode.TRACKING.value, TaskMode.PICKUP.value}:
            return self._rejected("UNSUPPORTED_TASK_MODE")
        task_mode = TaskMode(raw_mode)
        if task_mode is TaskMode.PICKUP and self.state.camera_error:
            return self._rejected("CAMERA_OFFLINE")
        if task_mode is TaskMode.PICKUP and self.state.pickup_sensor_enabled:
            if not self.state.pickup_sensor_online or self.state.pickup_sensor_level != 0:
                return self._rejected("PICKUP_SENSOR_NOT_READY")
        self.state.task_mode = task_mode
        self.departure = None
        self.lease.last_heartbeat = self.clock()
        return CoreResult((
            ("task_mode.changed", {"taskMode": task_mode.value}),
        ), True)

    def _handle_estop(
        self,
        session: ClientSession,
        payload: dict[str, Any],
    ) -> CoreResult:
        active = payload.get("active")
        if not isinstance(active, bool):
            return self._rejected("INVALID_ESTOP_STATE")
        if active:
            self.state.emergency_stop = True
            self.state.mode = GatewayMode.EMERGENCY_STOP
            self._force_stop()
            self.state.task_mode = TaskMode.TRACKING
            return CoreResult((("safety.estop", {"active": True}),), True)

        rejected = self._validate_lease(session, payload, require_id=False)
        if rejected is not None:
            return rejected
        self.state.emergency_stop = False
        self.state.mode = GatewayMode.PAUSED
        self._force_stop()
        self.state.task_mode = TaskMode.TRACKING
        self.lease.last_heartbeat = self.clock()
        return CoreResult((("safety.estop", {"active": False}),), True)

    def _handle_video_request(
        self,
        session: ClientSession,
        payload: dict[str, Any],
    ) -> CoreResult:
        if not self.state.video_available:
            return self._rejected("VIDEO_NOT_READY")
        return CoreResult((("video.ready", {
            "transport": "websocket-jpeg",
            "endpoint": "/video",
            "mimeType": "image/jpeg",
        }),))

    def _validate_lease(
        self,
        session: ClientSession,
        payload: dict[str, Any],
        *,
        require_id: bool = True,
    ) -> CoreResult | None:
        self.tick()
        if self.lease is None or self.lease.terminal_id != session.terminal_id:
            return self._rejected("CONTROL_LEASE_REQUIRED")
        if require_id and payload.get("leaseId") != self.lease.lease_id:
            return self._rejected("INVALID_CONTROL_LEASE")
        return None

    def _cancel_initialization(self, reason):
        self.gyro.cancel(reason)
        if self.initializing_home:
            self.initializing_home = False
            self.station.status = reason

    def _release_lease(self) -> None:
        if self.departure in ("pending", "reversing"):
            self.state.mode = GatewayMode.PAUSED
            self.state.motion = GatewayMotion.STOP
        self.departure = None
        self._end_home("接管已结束，返程停止")
        self._cancel_initialization("接管已结束")
        self.lease = None
        self.state.controller_name = "无人接管"

    def _force_stop(self) -> None:
        self.departure = None
        self._end_home("返程已停止")
        if self.station.active:
            self.station.stop("返程已停止")
        self._cancel_initialization("初始化已停止")
        self.state.motion = GatewayMotion.STOP
        self.state.manual_speed = 0.0

    @staticmethod
    def _rejected(reason: str) -> CoreResult:
        return CoreResult((("command.rejected", {"reason": reason}),))
