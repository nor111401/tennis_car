"""Tag RX framing and return to the initialized stand-off distance."""
import math
import struct


def wrapped(angle):
    return (angle + 180) % 360 - 180


class Station:
    MAX_AGE = .35
    ALIGN_RADIUS_CM = 100
    PULSE_MS = 180

    def __init__(self):
        self.buffer = bytearray()
        self.frame = None
        self.received = float("-inf")
        self.count = 0
        self.reference = None
        self.active = False
        self.status = "等待基站初始化"

    def receive(self, data, now):
        self.buffer.extend(data)
        while self.buffer:
            start = self.buffer.find(b"\xf0\x06")
            if start < 0:
                self.buffer[:] = b"\xf0" if self.buffer.endswith(b"\xf0") else b""
                break
            del self.buffer[:start]
            if len(self.buffer) < 10:
                break
            if self.buffer[9] != 0xaa:
                del self.buffer[0]
                continue
            raw = bytes(self.buffer[:10])
            del self.buffer[:10]
            peer, cm, angle, rssi = struct.unpack_from("<HHhB", raw, 2)
            self.frame = dict(id=f"{peer:04X}", cm=cm, angle=angle, rssi=rssi-256,
                              hex=raw.hex(" ").upper())
            self.received = now
            self.count += 1

    def fix(self, now):
        frame = self.frame
        if frame is None or now - self.received > self.MAX_AGE or frame["id"] != "0001":
            return None
        cm, angle = frame["cm"], frame["angle"]
        if 0 < cm < 65535 and abs(angle) <= 180:
            return cm, angle
        return None

    def initialize(self, fix, heading):
        distance, angle = fix
        self.reference = (distance, angle, heading)
        self.status = "已初始化"

    def stop_range(self):
        return 20

    def error(self, angle, heading):
        _, a0, h0 = self.reference
        return wrapped((a0 - angle) - (heading - h0))

    def start(self, now, distance):
        self.active = True
        self.status = "返程中"
        self.command = "STOP"
        self.phase = "approach"
        self.arc_sign = 1
        self.started = self.progress_at = now
        self.best_remaining = distance
        self.best_error = 180

    def stop(self, reason):
        self.active = False
        self.status = reason

    def step(self, now, heading):
        fix = self.fix(now)
        if fix is None or heading is None or self.reference is None:
            self.stop("定位中断，已停车")
            return "STOP"
        distance, angle = fix
        if distance <= self.stop_range():
            self.stop("已到基站停车距离")
            return "STOP"
        _, a0, h0 = self.reference
        bearing = wrapped((a0 - angle))
        if self.phase == "approach" and distance <= self.ALIGN_RADIUS_CM:
            self.phase = "align"
            self.arc_sign = 1 if bearing >= 0 else -1
            self.best_remaining = float("inf")
            self.command = "STOP"
        if self.phase == "align" and abs(bearing) <= 9 and distance <= self.ALIGN_RADIUS_CM + 9:
            self.phase = "final"
            self.command = "STOP"
            self.best_remaining = float("inf")
        target = bearing
        remaining = distance
        if self.phase == "align":
            # Aim for a nearby point on the alignment arc, never cut across the base.
            arc = bearing if abs(bearing) < 90 else self.arc_sign * (bearing * self.arc_sign % 360)
            waypoint = math.radians(arc - max(-35, min(35, arc)))
            theta = math.radians(bearing)
            dx = distance * math.cos(theta) - self.ALIGN_RADIUS_CM * math.cos(waypoint)
            dy = distance * math.sin(theta) - self.ALIGN_RADIUS_CM * math.sin(waypoint)
            target = math.degrees(math.atan2(dy, dx))
            remaining = abs(distance - self.ALIGN_RADIUS_CM) + self.ALIGN_RADIUS_CM * math.radians(abs(arc))
        error = wrapped(target - (heading - h0))
        if remaining < self.best_remaining - 3:
            self.best_remaining, self.progress_at = remaining, now
            self.best_error = abs(error)
        if abs(error) < self.best_error - 8:
            self.best_error, self.progress_at = abs(error), now
        if now - self.started > 90 or now - self.progress_at > 10 or remaining > self.best_remaining + 50:
            self.stop("返程未取得进展，已停车")
            return "STOP"
        tolerance = 20 if self.command == "FORWARD" else 7
        self.command = ("FORWARD" if abs(error) <= tolerance else
                        "TURN_RIGHT" if error > 0 else "TURN_LEFT")
        self.status = {"approach": "远距接近", "align": "对齐进站基准线", "final": "最后进站"}[self.phase]
        return self.command

    def telemetry(self, now, heading):
        fix = self.fix(now)
        ref = self.reference
        return {"uwbFrame": self.frame if now - self.received <= self.MAX_AGE else None,
                "homeDistanceCm": fix[0] if fix else None,
                "homeFilteredCm": fix[0] if fix else None,  # Older control pages.
                "uwbFrameCount": self.count, "homeStatus": self.status,
                "homeInitialized": ref is not None, "homeFixReady": fix is not None,
                "homeFace": "down" if ref else None,
                "homeRangeCm": ref[0] if ref else None,
                "homeStopCm": self.stop_range() if ref else None,
                "homeBearingDeg": self.error(fix[1], heading) if ref and fix and heading is not None else None}
