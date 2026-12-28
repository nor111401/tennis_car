"""I2C0 MPU6050 / MPU6500 relative heading for a vehicle driving on level ground."""
import math
import struct
import time
from statistics import fmean, pstdev


CHIPS = {0x68: "MPU6050", 0x70: "MPU6500"}
MAX_GAP = .25
STILL_SECONDS = 2.0


def configure(bus):
    for address in (0x68, 0x69):
        try:
            identity = bus.read_byte_data(address, 0x75)
        except OSError:
            continue
        if identity not in CHIPS:
            continue
        bus.write_byte_data(address, 0x6B, 1)  # Wake, gyro PLL clock
        time.sleep(.1)
        for register, value in ((0x6C, 0), (0x1A, 3), (0x1B, 24), (0x1C, 0),
                                (0x19, 19), (0x38, 0), (0x23, 0), (0x6A, 0),
                                (0x6A, 4)):
            bus.write_byte_data(address, register, value)
        time.sleep(.01)
        bus.read_byte_data(address, 0x3A)  # Clear latched overflow from the old FIFO.
        bus.write_byte_data(address, 0x6A, 0x40)
        bus.write_byte_data(address, 0x38, 0x10)
        bus.write_byte_data(address, 0x23, 0x78)  # Start the new 50 Hz accel + gyro stream.
        return address, CHIPS[identity]
    raise OSError("I2C0: MPU6050/6500 not found at 0x68 or 0x69")


def read_fifo(bus, address):
    # Reading the byte count does not consume samples. FIFO_R_W below does.
    for attempt in range(3):
        try:
            count = int.from_bytes(bytes(bus.read_i2c_block_data(address, 0x72, 2)), "big")
            break
        except OSError as exc:
            if attempt == 2:
                raise OSError(f"FIFO count read: {exc}") from exc
            time.sleep(.003)
    if count < 12:
        return []
    try:
        overflow = bus.read_byte_data(address, 0x3A) & 0x10
    except OSError as exc:
        # Reading INT_STATUS can clear the overflow flag even if the host saw an error.
        raise OSError(f"FIFO status read: {exc}") from exc
    if count >= 512 or overflow:
        raise OSError("gyro FIFO overflow")
    samples = []
    packets = count // 12
    while packets:
        n = min(2, packets)  # SMBus block transfers are limited to 32 bytes.
        try:
            block = bytes(bus.read_i2c_block_data(address, 0x74, 12 * n))
        except OSError as exc:
            raise OSError(f"FIFO sample read: {exc}") from exc
        if len(block) != 12 * n:
            raise OSError("short gyro FIFO read")
        for ax, ay, az, gx, gy, gz in struct.iter_unpack(">6h", block):
            if max(map(abs, (gx, gy, gz))) >= 32760:
                raise ValueError("gyro exceeded ±2000 °/s")
            samples.append((tuple(v / 16384 for v in (ax, ay, az)),
                            tuple(v / 16.4 for v in (gx, gy, gz))))
        packets -= n
    return samples


def sample_gyro(core, stop):
    while not stop.is_set():
        try:
            from smbus2 import SMBus
            with SMBus(0) as bus:
                address, model = configure(bus)
                last_ready = time.monotonic()
                while not stop.is_set():
                    now = time.monotonic()
                    samples = read_fifo(bus, address)
                    if samples:
                        last_ready = now
                        for i, sample in enumerate(samples):
                            captured = now - (len(samples) - i - 1) * .02
                            core.update_gyro(sample, model=model, captured_at=captured)
                    elif now - last_ready > MAX_GAP:
                        raise OSError("gyro FIFO data timeout")
                    stop.wait(.015)
        except (ImportError, OSError, ValueError, struct.error) as exc:
            print(f"Gyro acquisition interrupted: {exc}", flush=True)
            core.update_gyro(None, error=str(exc))
            stop.wait(1)


class RelativeHeading:
    def __init__(self):
        self.last_sample = -math.inf
        self.heading = None
        self.previous_rate = 0.
        self.bias = (0., 0., 0.)
        self.up = (0., 0., 1.)
        self.model = None
        self.error = None
        self.running = False  # Explicit calibration requested by a control client
        self.auto_zero = True
        self.window = []
        self.status = "请暂停并静置车辆"
        self.deadline = -math.inf

    def start(self, now):
        self.window.clear()
        self.auto_zero = False
        self.running = True
        self.deadline = now + 15
        self.status = "保持静止，正在校准"

    def cancel(self, reason):
        if self.running:
            self.window.clear()
            self.running = False
            self.status = reason

    def lost_reference(self):
        self.window.clear()
        if self.heading is not None or self.running:
            self.auto_zero = False
        self.running = False
        self.heading = None
        self.status = "请暂停并静置车辆" if self.auto_zero else "采样中断，请静止校准并归零"

    def observe(self, sample, now, parked, model=None, error=None):
        self.error = error
        dt = now - self.last_sample
        if sample is None:
            self.lost_reference()
            if error:
                self.status = f"陀螺仪采样中断（{error}），请按示意图重新初始化"
            self.last_sample = -math.inf
            return
        if dt > MAX_GAP and math.isfinite(self.last_sample):
            self.lost_reference()
            self.status = f"陀螺仪缺少 {dt:.2f} 秒采样，请按示意图重新初始化"
        self.model = model
        self.last_sample = now
        accel, gyro = sample
        if self.heading is not None and 0 < dt <= MAX_GAP:
            rate = -sum((g - b) * u for g, b, u in zip(gyro, self.bias, self.up))
            self.heading = (self.heading + .5 * (self.previous_rate + rate) * dt) % 360
            self.previous_rate = rate
        if self.running and now >= self.deadline:
            self.cancel("未取得连续静止样本，请重试")
        if not (self.running or self.auto_zero):
            return
        if not parked:
            self.window.clear()
            self.cancel("车辆状态变化，校准已停止")
            self.status = "请停车后静止校准"
            return
        if not .85 <= math.hypot(*accel) <= 1.15 or max(map(abs, gyro)) > 8:
            self.window.clear()
            self.status = "检测到运动，请保持静止"
            return
        self.status = "保持静止，正在校准"
        self.window.append((now, accel + gyro))
        if now - self.window[0][0] < STILL_SECONDS:
            return
        axes = list(zip(*(values for _, values in self.window)))
        enough = len(self.window) >= 80
        self.window.clear()
        if (not enough or any(pstdev(a) > .015 for a in axes[:3])
                or any(pstdev(g) > .20 for g in axes[3:])):
            self.status = "采样不稳定，请保持静止"
            return
        gravity = tuple(map(fmean, axes[:3]))
        self.up = tuple(v / math.hypot(*gravity) for v in gravity)
        self.bias = tuple(map(fmean, axes[3:]))
        self.heading = self.previous_rate = 0.
        self.running = self.auto_zero = False
        self.status = "已归零 · 顺时针为正"
        return True

    def telemetry(self, now):
        online = now - self.last_sample <= MAX_GAP
        return {"gyroOnline": online, "gyroModel": self.model, "gyroCalibrating": self.running,
                "relativeHeadingDeg": self.heading if online else None,
                "gyroStatus": self.status, "gyroError": self.error}
