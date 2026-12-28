import {
  Motion,
  RobotMode,
  createDrivePayload,
  createModePayload,
} from "./protocol.js";
import {
  ConnectionStatus,
  canSendManualDrive,
  createInitialState,
  isControlLeaseError,
  reduceState,
} from "./state.js";
import { RobotTransport } from "./transport.js";
import { RobotVideoSession } from "./video.js";
import { getContainedMediaRect, getCoveredMediaRect, mapNormalizedBoxToPixels } from "./overlay.js";
import { observeFullFrameLayout } from "./layout.js";
import { ExternalCamera } from "./external-camera.js";

const TOKEN_STORAGE_KEY = "tennis-gateway-token";
const ENDPOINT_STORAGE_KEY = "tennis-endpoint";
const CURRENT_GATEWAY_ENDPOINT = "ws://192.168.126.9:8765/ws";
const PREVIOUS_GATEWAY_ENDPOINTS = ["ws://192.168.0.108:8765/ws", "ws://10.183.95.9:8765/ws"];
const elements = Object.fromEntries(
  [...document.querySelectorAll("[id]")].map((element) => [element.id, element]),
);
const modeButtons = [...document.querySelectorAll(".mode-button")];
const driveButtons = [...document.querySelectorAll(".drive-button")];

const terminalId = getOrCreateTerminalId();
let state = createInitialState();
let transport = null;
let activeMotion = Motion.STOP;
let driveTimer = null;
const externalCamera = new ExternalCamera(elements);
const usesExternalCamera = () => elements["camera-source"].value === "external";
let videoRequested = false;
let robotVideoReady;
let robotCameraError;

const videoSession = new RobotVideoSession(
  elements["robot-video"],
  (type, payload) => transport?.send(type, payload),
  (status) => {
    if (usesExternalCamera()) return;
    elements["video-status"].textContent = status;
    elements["video-placeholder"].hidden = videoSession.connected;
    renderTargetBox();
    logEvent(status);
  },
  () => {
    if (usesExternalCamera()) return;
    elements["video-placeholder"].hidden = true;
    renderTargetBox();
  },
);

function getOrCreateTerminalId() {
  const stored = localStorage.getItem("tennis-terminal-id");
  if (stored) {
    return stored;
  }
  const generated = globalThis.crypto?.randomUUID?.()
    || `terminal-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  localStorage.setItem("tennis-terminal-id", generated);
  return generated;
}

function dispatch(event) {
  state = reduceState(state, event);
  render();
}

function updateVideoAvailability(ready, error) {
  robotVideoReady = ready;
  robotCameraError = error;
  if (usesExternalCamera()) return;
  if (ready === false) {
    if (videoRequested) videoSession.close();
    videoRequested = false;
    elements["video-placeholder"].hidden = false;
    elements["target-box"].hidden = true;
    elements["video-status"].textContent = error
      ? error.replace(/^camera runtime: [^:]+: /, "") : "等待树莓派摄像头出帧";
  } else if (!videoRequested) {
    videoRequested = true;
    videoSession.request();
  }
}

function updateConnection(status, detail) {
  if (status === ConnectionStatus.OFFLINE) {
    videoSession.close();
    videoRequested = false;
    if (!usesExternalCamera()) {
      elements["video-placeholder"].hidden = false;
      elements["video-status"].textContent = "控制通道已断开";
    }
  }
  dispatch({ type: "connection", status, detail });
  logEvent(detail);
}

function connectRealRobot() {
  disconnect();
  const endpoint = elements.endpoint.value.trim();
  if (!endpoint.startsWith("ws://") && !endpoint.startsWith("wss://")) {
    updateConnection(ConnectionStatus.ERROR, "地址必须以 ws:// 或 wss:// 开头");
    return;
  }
  localStorage.setItem(ENDPOINT_STORAGE_KEY, endpoint);
  transport = new RobotTransport({
    terminalId,
    onMessage: handleMessage,
    onStatus: updateConnection,
  });
  transport.connect(endpoint, elements.token.value).catch(() => {});
}

function disconnect() {
  videoRequested = false;
  stopDrive(true);
  if (transport && state.hasControl) {
    transport.send("control.release", { leaseId: state.leaseId });
  }
  videoSession.close();
  if (transport) {
    const previous = transport;
    transport = null;
    previous.close();
  }
  dispatch({
    type: "connection",
    status: ConnectionStatus.OFFLINE,
    detail: "连接已关闭",
  });
  if (!usesExternalCamera()) {
    elements["video-placeholder"].hidden = false;
    elements["video-status"].textContent = "等待视频";
  }
}

function handleMessage(message) {
  const payload = message.payload || {};
  switch (message.type) {
    case "session.welcome":
      if (elements.token.value) {
        localStorage.setItem(TOKEN_STORAGE_KEY, elements.token.value);
      }
      logEvent(`已连接 ${payload.robotName || "树莓派小车"}`);
      updateVideoAvailability(payload.videoReady);
      break;
    case "state.telemetry":
      if (typeof payload.videoReady === "boolean") {
        updateVideoAvailability(payload.videoReady, payload.cameraError);
      }
      dispatch({ type: "telemetry", payload, receivedAt: Date.now() });
      break;
    case "control.granted":
      dispatch({
        type: "control.granted",
        leaseId: payload.leaseId,
        controllerName: payload.controllerName,
      });
      logEvent("本终端已取得车辆控制权");
      break;
    case "control.released":
      stopDrive(true);
      dispatch({ type: "control.released", controllerName: payload.controllerName });
      logEvent("车辆控制权已释放");
      break;
    case "control.denied":
      logEvent(`接管失败：${payload.reason || "已有其他控制者"}`);
      break;
    case "mode.changed":
      stopDrive(true);
      dispatch({ type: "mode", mode: payload.mode });
      logEvent(`工作模式已切换为 ${payload.mode}`);
      break;
    case "task_mode.changed":
      dispatch({ type: "task-mode", taskMode: payload.taskMode });
      logEvent(`作业模式已切换为 ${payload.taskMode === "PICKUP" ? "捡球模式" : "追踪模式"}`);
      break;
    case "safety.estop":
      stopDrive(true);
      dispatch({ type: "estop", active: Boolean(payload.active) });
      logEvent(payload.active ? "紧急停车已锁定" : "紧急停车已解除，当前保持暂停");
      break;
    case "video.ready":
      if (usesExternalCamera() || !videoRequested) break;
      videoSession.connect(payload, {
        controlUrl: elements.endpoint.value.trim(),
        token: elements.token.value,
        terminalId,
      });
      break;
    case "command.rejected":
      if (isControlLeaseError(payload.reason)) {
        stopDrive(false);
        dispatch({ type: "control.lost", controllerName: "无人接管" });
        elements["estop-reset-dialog"].close();
        logEvent("控制权已失效，请重新申请接管");
      } else {
        logEvent(`指令被拒绝：${payload.reason || "未知原因"}`);
      }
      break;
    case "server.error":
      logEvent(`服务端错误：${payload.message || "未知错误"}`);
      break;
    default:
      break;
  }
}

function requestControl() {
  if (!transport) {
    logEvent("请先连接小车");
    return;
  }
  if (state.hasControl) {
    stopDrive(true);
    transport.send("control.release", { leaseId: state.leaseId });
  } else {
    transport.send("control.request", {
      terminalName: "Windows 控制终端",
      requestedTtlMs: 1000,
    });
  }
}

function requestMode(mode) {
  if (!state.hasControl || !transport) {
    logEvent("切换模式前需要申请控制权");
    return;
  }
  if (state.emergencyStop) {
    logEvent("请先解除紧急停车");
    return;
  }
  stopDrive(true);
  transport.send("mode.set", createModePayload(mode, state.leaseId));
}

function toggleTaskMode() {
  if (state.mode === "AUTO") {
    logEvent("自动模式会在小球从画面下沿消失后自行切换捡球模式");
    return;
  }
  if (!transport || !state.hasControl) {
    logEvent("切换追踪/捡球模式前需要申请控制权");
    return;
  }
  if (state.emergencyStop || !state.modeGpioEnabled || !state.modeGpioOnline) {
    logEvent("GPIO输出当前不可用，无法切换追踪/捡球模式");
    return;
  }
  transport.send("task_mode.set", {
    taskMode: state.taskMode === "TRACKING" ? "PICKUP" : "TRACKING",
    leaseId: state.leaseId,
  });
}

function toggleEmergencyStop() {
  if (!transport) {
    logEvent("未连接，无法发送紧急停车指令");
    return;
  }
  if (state.emergencyStop && !state.hasControl) {
    logEvent("解除紧急停车前需要先申请控制权");
    return;
  }
  if (state.emergencyStop) {
    elements["estop-reset-dialog"].showModal();
    return;
  }
  stopDrive(true);
  transport.send("safety.estop", {
    active: true,
    reason: "operator-button",
  });
}

function handleEmergencyResetDialog() {
  const dialog = elements["estop-reset-dialog"];
  if (dialog.returnValue !== "confirm") {
    return;
  }
  if (!transport || !state.emergencyStop || !state.hasControl) {
    logEvent("解除紧急停车失败：控制权已失效，请重新申请控制权");
    return;
  }
  stopDrive(true);
  transport.send("safety.estop", {
    active: false,
    leaseId: state.leaseId,
    reason: "operator-reset",
  });
}

function currentSpeed() {
  return Number(elements["speed-slider"].value) / 100;
}

function startDrive(motion) {
  if (motion === Motion.STOP) {
    stopDrive(true);
    return;
  }
  if (!canSendManualDrive(state) || !transport) {
    logEvent("手动驾驶未启用");
    return;
  }
  if (activeMotion !== motion) {
    stopDrive(false);
    activeMotion = motion;
    setPressedButton(motion);
  }
  sendDrive(motion, true);
  if (driveTimer === null) {
    driveTimer = window.setInterval(() => sendDrive(activeMotion, true), 100);
  }
}

function sendDrive(motion, pressed) {
  if (!transport || (!canSendManualDrive(state) && motion !== Motion.STOP)) {
    return;
  }
  const payload = createDrivePayload({
    direction: motion,
    speed: currentSpeed(),
    leaseId: state.leaseId,
    pressed,
  });
  transport.send("control.command", payload);
}

function stopDrive(forceSend = false) {
  if (driveTimer !== null) {
    window.clearInterval(driveTimer);
    driveTimer = null;
  }
  const wasMoving = activeMotion !== Motion.STOP;
  activeMotion = Motion.STOP;
  setPressedButton(Motion.STOP);
  if ((wasMoving || forceSend) && transport) {
    sendDrive(Motion.STOP, false);
  }
}

function setPressedButton(motion) {
  for (const button of driveButtons) {
    button.classList.toggle("pressed", button.dataset.motion === motion);
  }
}

function renderGyro() {
  const connected = state.connection === ConnectionStatus.ONLINE;
  const online = connected && state.gyroOnline;
  const valid = online && Number.isFinite(state.relativeHeadingDeg);
  const heading = valid ? Math.round(state.relativeHeadingDeg) % 360 : 0;
  elements["heading-value"].textContent = valid ? `${heading}°` : "—";
  elements["heading-arrow"].hidden = !valid;
  elements["heading-arrow"].style.transform = `rotate(${heading}deg)`;
  const detail = [state.gyroModel, state.gyroStatus].filter(Boolean).join(" · ");
  elements["compass-status"].textContent = !connected ? "等待连接" : !online ? "陀螺仪离线" : detail;
  elements["compass-status"].title = connected ? state.gyroError || "" : "";
}

function renderStation() {
  const connected = state.connection === ConnectionStatus.ONLINE;
  const frame = connected && state.uwbFrame;
  const returning = connected && state.mode === "RETURNING";
  elements["station-reading"].textContent = frame
    ? `${frame.id} · ${frame.cm} cm · 原始角 ${frame.angle}° · ${frame.rssi} dBm`
    : connected ? "等待标签数据" : "等待连接";
  elements["station-frame"].textContent = frame ? frame.hex : "—";
  elements["home-status"].textContent = connected ? state.homeStatus || "等待初始化" : "等待连接";
  const bearing = Number.isFinite(state.homeBearingDeg) ? ` · 相对车头 ${Math.round(state.homeBearingDeg)}°（右为正）` : "";
  elements["home-guidance"].textContent = connected && state.homeInitialized
    ? `停车范围 ≤ ${state.homeStopCm} cm · 当前距离 ${state.homeDistanceCm ?? "—"} cm${bearing}`
    : "车头正对基站，接管并暂停，初始化期间静置约 2 秒。";
  const blocked = [
    [!connected, "等待连接"],
    [!state.hasControl, "请先取得控制权"],
    [state.emergencyStop, "急停已锁定"],
    [state.mode !== "PAUSED" || state.motion !== Motion.STOP, "请切换到暂停并停车"],
    [state.taskMode !== "TRACKING", "请先关闭收集装置"],
    [!state.gyroOnline, state.gyroError || "等待陀螺仪在线"],
    [!state.homeFixReady, "等待有效 UWB 帧"],
    [!state.cameraOnline, "等待摄像头在线"],
    [!state.motorOnline || !state.uartOnline, "等待底盘串口就绪"],
    [state.modeGpioEnabled && (!state.modeGpioOnline || state.modeGpioLevel !== 0), "等待收集装置关闭"],
  ].find(([active]) => active);
  const ready = !blocked && !state.gyroCalibrating;
  if (connected && blocked && !state.gyroCalibrating) {
    elements["home-guidance"].textContent = `初始化条件：${blocked[1]}`;
  }
  const initializing = connected && state.gyroCalibrating;
  elements["home-init"].textContent = initializing ? "取消初始化" : "一键初始化";
  elements["home-init"].disabled = initializing ? !state.hasControl : !ready;
  if ((!ready || initializing) && elements["placement-dialog"].open) elements["placement-dialog"].close("cancel");
  elements["home-start"].textContent = returning ? "取消返程" : "返回基站";
  elements["home-start"].disabled = !connected || !state.hasControl || state.emergencyStop;
}

function render() {
  renderGyro();
  renderStation();
  const statusClass = state.connection.toLowerCase();
  elements["connection-pill"].className = `status-pill ${statusClass}`;
  elements["connection-text"].textContent = connectionLabel(state.connection);
  elements["connect-button"].textContent = state.connection === ConnectionStatus.ONLINE
    ? "重新连接"
    : "连接小车";

  for (const button of modeButtons) {
    button.classList.toggle("active", button.dataset.mode === state.mode);
    button.disabled = !state.hasControl || state.emergencyStop;
  }

  const pickupMode = state.taskMode === "PICKUP";
  elements["task-mode-label"].textContent = pickupMode ? "捡球模式" : "追踪模式";
  elements["task-mode-button"].textContent = pickupMode
    ? "切换至追踪模式"
    : "切换至捡球模式";
  const gpioLevel = state.modeGpioLevel === 1 ? "HIGH" : "LOW";
  elements["task-mode-status"].textContent = state.modeGpioOnline
    ? `BCM${state.modeGpioPin} · ${gpioLevel} · GPIO正常`
    : `BCM${state.modeGpioPin} · ${state.modeGpioError ? "GPIO故障" : "GPIO离线"}`;
  elements["task-mode-status"].className = state.modeGpioOnline ? "good" : "bad";
  elements["task-mode-button"].disabled = !state.hasControl
    || state.mode === "AUTO"
    || state.emergencyStop
    || !state.modeGpioEnabled
    || !state.modeGpioOnline;

  elements["controller-state"].textContent = state.controllerName;
  elements["lease-title"].textContent = state.hasControl ? "本终端正在接管" : "只读观察";
  elements["lease-detail"].textContent = state.hasControl
    ? "释放前其他终端只能观看"
    : "申请控制权后才能切换模式";
  elements["lease-button"].textContent = state.hasControl ? "释放控制" : "申请接管";

  const manualEnabled = canSendManualDrive(state);
  document.querySelector(".manual-card").classList.toggle("enabled", manualEnabled);
  elements["manual-lock"].textContent = manualEnabled
    ? "手动控制已启用 · 松开方向立即停车"
    : "切换到手动模式并取得控制权后启用";
  for (const button of driveButtons) {
    button.disabled = !manualEnabled;
  }

  elements["speed-value"].textContent = `${elements["speed-slider"].value}%`;
  elements["motion-state"].textContent = state.motion;
  elements["vehicle-motion"].textContent = state.motion;
  elements["mode-badge"].textContent = state.gyroCalibrating ? "静止校准" : state.mode;

  elements["estop-button"].classList.toggle("latched", state.emergencyStop);
  elements["estop-button"].disabled = state.emergencyStop && !state.hasControl;
  elements["estop-button"].querySelector("strong").textContent = state.emergencyStop
    ? "解除紧急停车"
    : "紧急停车";
  elements["estop-button"].querySelector("small").textContent = state.emergencyStop
    ? (state.hasControl ? "解除后保持暂停，请再选择自动追球" : "请先申请控制权后解除")
    : "立即中断所有运动输出";

  const confidencePercent = `${Math.round((state.confidence || 0) * 100)}%`;
  const ballLabel = state.ballDetected ? "已锁定" : "未发现";
  if (!usesExternalCamera()) {
    elements["ball-state"].textContent = ballLabel;
    elements["confidence-state"].textContent = confidencePercent;
    elements["inference-state"].textContent = `${Math.round(state.inferenceMs || 0)} ms`;
    elements["search-state"].textContent = state.searchPhase || "IDLE";
    elements["fps-badge"].textContent = `${Number(state.cameraFps || 0).toFixed(1)} FPS`;
    elements["latency-badge"].textContent = state.latencyMs == null ? "-- ms" : `${Math.round(state.latencyMs)} ms`;
  } else {
    externalCamera.stats();
  }

  elements["motor-state"].textContent = state.motorOnline ? "在线" : "离线";
  elements["motor-state"].className = state.motorOnline ? "good" : "bad";
  elements["uart-state"].textContent = state.uartOnline ? "正常" : "离线";
  elements["uart-state"].className = state.uartOnline ? "good" : "bad";
  if (!usesExternalCamera()) {
    elements["vision-target"].textContent = ballLabel;
    elements["vision-fps"].textContent = `${Number(state.cameraFps || 0).toFixed(1)} FPS`;
    elements["vision-confidence"].textContent = confidencePercent;
  }

  renderTargetBox();
}

function renderTargetBox() {
  const box = elements["target-box"];
  const stage = elements["video-stage"];
  const image = elements["robot-video"];
  if (usesExternalCamera() || !videoSession.connected || !state.ballDetected || state.ballX == null || state.ballY == null) {
    box.hidden = true;
    return;
  }
  const width = Math.max(0.04, Number(state.ballWidth || 0.10));
  const height = Math.max(0.04, Number(state.ballHeight || width));
  const left = Math.max(0, Math.min(1 - width, state.ballX - width / 2));
  const top = Math.max(0, Math.min(1 - height, state.ballY - height / 2));
  const stageRect = stage.getBoundingClientRect();
  const getMediaRect = getComputedStyle(image).objectFit === "cover"
    ? getCoveredMediaRect : getContainedMediaRect;
  const mediaRect = getMediaRect(
    stageRect.width,
    stageRect.height,
    image.naturalWidth || image.clientWidth,
    image.naturalHeight || image.clientHeight,
  );
  const pixels = mapNormalizedBoxToPixels(mediaRect, {
    x: left,
    y: top,
    width,
    height,
  }, state.videoInferenceRegion);
  if (!mediaRect.width || !mediaRect.height || !pixels.width || !pixels.height) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  box.style.left = `${pixels.left / stageRect.width * 100}%`;
  box.style.top = `${pixels.top / stageRect.height * 100}%`;
  box.style.width = `${pixels.width / stageRect.width * 100}%`;
  box.style.height = `${pixels.height / stageRect.height * 100}%`;
  elements["target-label"].textContent = `TENNIS ${Math.round(state.confidence * 100)}%`;
}

function connectionLabel(status) {
  return {
    OFFLINE: "未连接",
    CONNECTING: "连接中",
    ONLINE: "在线",
    ERROR: "连接错误",
  }[status] || status;
}

function logEvent(message) {
  if (!message) {
    return;
  }
  const item = document.createElement("li");
  const time = document.createElement("time");
  const text = document.createElement("span");
  time.textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false });
  text.textContent = message;
  item.append(time, text);
  elements["event-log"].prepend(item);
  while (elements["event-log"].children.length > 40) {
    elements["event-log"].lastElementChild.remove();
  }
}

function clearSavedToken() {
  localStorage.removeItem(TOKEN_STORAGE_KEY);
  elements.token.value = "";
  logEvent("已清除本机保存的访问令牌");
}

elements["connect-button"].addEventListener("click", connectRealRobot);
elements["lease-button"].addEventListener("click", requestControl);

elements["home-init"].addEventListener("click", () => {
  if (state.gyroCalibrating) {
    transport?.send("gyro.calibrate", { leaseId: state.leaseId, active: false });
  } else {
    elements["placement-dialog"].returnValue = "cancel";
    elements["placement-dialog"].showModal();
  }
});
elements["placement-dialog"].addEventListener("close", () => {
  if (elements["placement-dialog"].returnValue === "confirm" && !elements["home-init"].disabled && !state.gyroCalibrating) {
    transport?.send("home.command", { leaseId: state.leaseId, action: "initialize" });
  }
});
elements["home-start"].addEventListener("click", () => {
  transport?.send("home.command", { leaseId: state.leaseId, action: state.mode === "RETURNING" ? "cancel" : "start" });
});
elements["task-mode-button"].addEventListener("click", toggleTaskMode);
elements["estop-button"].addEventListener("click", toggleEmergencyStop);
elements["estop-reset-dialog"].addEventListener("close", handleEmergencyResetDialog);
elements["clear-log"].addEventListener("click", () => elements["event-log"].replaceChildren());
elements["speed-slider"].addEventListener("input", render);

for (const button of modeButtons) {
  button.addEventListener("click", () => requestMode(button.dataset.mode));
}

for (const button of driveButtons) {
  const motion = button.dataset.motion;
  button.addEventListener("pointerdown", (event) => {
    event.preventDefault();
    button.setPointerCapture?.(event.pointerId);
    startDrive(motion);
  });
  button.addEventListener("pointerup", () => stopDrive(true));
  button.addEventListener("pointercancel", () => stopDrive(true));
  button.addEventListener("lostpointercapture", () => stopDrive(true));
}

const keyMotion = new Map([
  ["KeyW", Motion.FORWARD],
  ["ArrowUp", Motion.FORWARD],
  ["KeyS", Motion.REVERSE],
  ["ArrowDown", Motion.REVERSE],
  ["KeyA", Motion.TURN_LEFT],
  ["ArrowLeft", Motion.TURN_LEFT],
  ["KeyD", Motion.TURN_RIGHT],
  ["ArrowRight", Motion.TURN_RIGHT],
]);

window.addEventListener("keydown", (event) => {
  if (elements["placement-dialog"].open) return;
  if (event.target instanceof HTMLInputElement) {
    return;
  }
  if (event.code === "Space") {
    event.preventDefault();
    if (!event.repeat && !state.emergencyStop) {
      toggleEmergencyStop();
    }
    return;
  }
  const motion = keyMotion.get(event.code);
  if (motion) {
    event.preventDefault();
    if (!event.repeat) {
      startDrive(motion);
    }
  }
});

window.addEventListener("keyup", (event) => {
  if (keyMotion.has(event.code)) {
    event.preventDefault();
    stopDrive(true);
  }
});

window.addEventListener("blur", () => stopDrive(true));
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    stopDrive(true);
  }
});
window.setInterval(() => {
  if (transport && state.hasControl) {
    transport.send("control.heartbeat", {
      leaseId: state.leaseId,
      mode: state.mode,
      activeMotion,
    });
  }
}, 250);

window.addEventListener("beforeunload", () => {
  stopDrive(true);
  transport?.close();
});
window.addEventListener("resize", renderTargetBox);

const savedEndpoint = localStorage.getItem(ENDPOINT_STORAGE_KEY);
if (!savedEndpoint || PREVIOUS_GATEWAY_ENDPOINTS.includes(savedEndpoint)) {
  elements.endpoint.value = CURRENT_GATEWAY_ENDPOINT;
  localStorage.setItem(ENDPOINT_STORAGE_KEY, CURRENT_GATEWAY_ENDPOINT);
} else {
  elements.endpoint.value = savedEndpoint;
}
const savedToken = localStorage.getItem(TOKEN_STORAGE_KEY);
if (savedToken) {
  elements.token.value = savedToken;
}
elements["clear-token-button"].addEventListener("click", clearSavedToken);

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("./service-worker.js").catch(() => {});
  });
}

logEvent("终端已就绪，当前处于只读安全状态");
elements["camera-source"].addEventListener("change", () => {
  videoRequested = false;
  videoSession.close();
  externalCamera.key = null;
  externalCamera.setActive(usesExternalCamera());
  elements["robot-video"].alt = usesExternalCamera() ? "外置摄像头实时画面" : "树莓派摄像头实时画面";
  if (!usesExternalCamera()) {
    elements["robot-video"].hidden = false;
    elements["video-status"].textContent = "等待树莓派视频";
    if (state.connection === ConnectionStatus.ONLINE) {
      updateVideoAvailability(robotVideoReady, robotCameraError);
    }
  }
  render();
});
if (new URLSearchParams(location.search).get("camera") === "external") {
  elements["camera-source"].value = "external";
  elements["camera-source"].dispatchEvent(new Event("change"));
}
render();
observeFullFrameLayout(elements["robot-video"], renderTargetBox);
