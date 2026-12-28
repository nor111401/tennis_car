import math
import struct
import unittest

from robot_gateway.core import GatewayMode, GatewayMotion, RobotGatewayCore, TaskMode
from robot_gateway.homing import Station, wrapped
from test_robot_gateway import envelope, reply_reason
from test_zmotord_uart import FakeClock, MemoryTransport
from zmotord_uart import Motion, MotorConfig, MotorController


def frame(cm, angle, peer=1):
    return b"\xf0\x06" + struct.pack("<HHhB", peer, cm, angle, 212) + b"\xaa"


class StationTests(unittest.TestCase):
    def test_return_preempts_motion_and_waits_for_collector_and_fix(self):
        for mode in (GatewayMode.AUTO, GatewayMode.MANUAL, GatewayMode.PAUSED):
            with self.subTest(mode=mode):
                clock = FakeClock()
                core = RobotGatewayCore(clock)
                core.configure_runtime(video_available=True, motor_output_enabled=True,
                                       mode_gpio_enabled=True, boot_mode=GatewayMode.PAUSED)
                core.state.mode, core.state.motion = mode, GatewayMotion.FORWARD
                core.state.task_mode, core.state.pickup_result = TaskMode.PICKUP, "WAITING"
                core.state.camera_online = core.state.motor_online = core.state.uart_online = True
                core.update_mode_gpio(online=True, level=1)
                core.station.initialize((10, 30), 0)
                core.open_session("pc", "pc", 1)
                core.handle(envelope("pc", 2, "control.request", {}))
                result = core.handle(envelope("pc", 3, "home.command",
                                              dict(leaseId=core.lease.lease_id, action="start")))
                self.assertTrue(result.state_changed)
                self.assertEqual(core.state.mode, GatewayMode.RETURNING)
                self.assertEqual(core.state.task_mode, TaskMode.TRACKING)
                self.assertEqual(core.state.pickup_result, "CANCELLED")
                self.assertEqual(core.finish_pickup_feedback("TIMEOUT"), "CANCELLED")
                self.assertEqual(core.home_motion(False), "STOP")
                for _ in range(5):
                    clock.advance(.02)
                    core.update_uwb(frame(120, 30))
                core.gyro.heading, core.gyro.last_sample = 0, clock()
                self.assertEqual(core.home_motion(False), "STOP")
                core.update_mode_gpio(online=True, level=0)
                self.assertEqual(core.home_motion(False), "FORWARD")

    def test_one_button_captures_post_zero_fix_only_on_success(self):
        for outcome in ("success", "lost_fix", "cancel", "disconnect"):
            with self.subTest(outcome=outcome):
                clock = FakeClock()
                core = RobotGatewayCore(clock)
                core.configure_runtime(video_available=True, motor_output_enabled=True, boot_mode=GatewayMode.PAUSED)
                core.state.motor_online = core.state.uart_online = core.state.camera_online = True
                core.open_session("pc", "pc", 1)
                core.handle(envelope("pc", 2, "control.request", {}))
                lease = core.lease.lease_id
                still = ((0., 0., 1.), (0., 0., .5))
                for _ in range(5):
                    clock.advance(.02)
                    core.update_uwb(frame(40, 15))
                    core.update_gyro(still)
                result = core.handle(envelope("pc", 3, "home.command",
                                     dict(action="initialize", leaseId=lease)))
                self.assertTrue(result.state_changed)
                self.assertIsNone(core.station.reference)
                for i in range(120):
                    clock.advance(.02)
                    if i == 10 and outcome == "disconnect":
                        core.disconnect("pc")
                    if i == 10 and outcome == "cancel":
                        core.handle(envelope("pc", 29, "gyro.calibrate", dict(active=False, leaseId=lease)))
                    if i % 10 == 0 and outcome != "disconnect":
                        core.handle(envelope("pc", 20+i, "control.heartbeat", dict(leaseId=lease)))
                    if outcome != "lost_fix":
                        core.update_uwb(frame(50, 17))
                    core.update_gyro(still)
                self.assertFalse(core.initializing_home)
                if outcome == "success":
                    self.assertEqual(core.station.reference, (50, 17, 0))
                    core.handle(envelope("pc", 201, "mode.set", dict(mode="AUTO", leaseId=lease)))
                    self.assertEqual(core.departure_step(False), "START")
                    for seq in (202, 203, 204):
                        clock.advance(.3)
                        core.handle(envelope("pc", seq, "control.heartbeat", dict(leaseId=lease)))
                        self.assertEqual(core.departure_step(False), "HOLD")
                    clock.advance(.11)
                    self.assertEqual(core.departure_step(False), "SEARCH")
                    self.assertFalse(core.control_snapshot()["departing"])
                    for seq, mode in [(205,"PAUSED"), (206,"AUTO")]:
                        core.handle(envelope("pc", seq, "mode.set", dict(mode=mode, leaseId=lease)))
                    self.assertFalse(core.control_snapshot()["departing"])
                else:
                    self.assertIsNone(core.station.reference)

    def test_leave_station_uart_commands(self):
        clock, uart = FakeClock(), MemoryTransport()
        motor = MotorController(MotorConfig(enabled=True), transport=uart, clock=clock)
        self.assertEqual(motor.reverse_from_station(), Motion.REVERSE)
        self.assertEqual(motor.active_high_pwm, 2400)
        self.assertEqual(motor.active_command_time_ms, 1000)
        clock.advance(1.)
        self.assertEqual(motor.search_after_departure(), Motion.TURN_LEFT)
        self.assertIn(b"#255P1500T0000!", uart.writes[-5:])

    def test_real_frame_fragments_noise_and_staleness(self):
        s = Station()
        wire = bytes.fromhex("F0 06 01 00 09 00 DB FF D4 AA")
        s.receive(b"\xf0\x06baddata!" + wire[:1], 0)
        s.receive(wire[1:6], .01)
        s.receive(wire[6:] + wire, .02)
        self.assertEqual(s.count, 2)
        self.assertEqual(s.frame, dict(id="0001", cm=9, angle=-37, rssi=-44, hex=wire.hex(" ").upper()))
        self.assertIsNone(s.telemetry(1, 0)["uwbFrame"])
        for i, angle in enumerate((179, -180, -179)):
            s.receive(frame(125, angle), 2 + i*.05)
        self.assertEqual(s.fix(2.11), (125, -179))
        s.receive(frame(125, 2, peer=3), 2.12)
        self.assertIsNone(s.fix(2.12))

    def test_simulated_return_with_fixed_base_and_wrap(self):
        for start_x, start_y in [(-230, -130), (200, 5), (160, -100)]:
            s = Station()
            s.initialize((60, 176), 350)
            # World +X follows the car's nose at initialization. +Y is right.
            x, y, yaw = start_x, start_y, 265.
            s.start(0, math.hypot(x,y))
            motions = set()
            phases = set()
            for i in range(1600):
                now = i*.05
                angle = math.degrees(math.atan2(-y, -x))
                s.receive(frame(round(math.hypot(x,y)), round(wrapped(176 - angle))), now)
                if i < 3:
                    continue
                motion = s.step(now, (350 + yaw) % 360)
                motions.add(motion)
                if not s.active:
                    break
                self.assertNotEqual(motion, "STOP")
                phases.add(s.phase)
                if s.phase == "final":
                    self.assertLess(abs(y), 19)  # 9 degrees at the outer alignment radius, plus rounding.
                if motion == "FORWARD":
                    x += 2.2*math.cos(math.radians(yaw))
                    y += 2.2*math.sin(math.radians(yaw))
                elif motion.startswith("TURN"):
                    yaw += 3 if motion == "TURN_RIGHT" else -3
            self.assertEqual(s.status, "已到基站停车距离")
            self.assertLessEqual(round(math.hypot(x,y)), 20)  # Tag reports whole centimetres.
            self.assertEqual(phases, {"approach", "align", "final"})
            self.assertIn("FORWARD", motions)
            self.assertAlmostEqual(s.error(176, 20), -30)

    def test_wrong_direction_and_no_progress_stop(self):
        for drift, reason in [(60, "未取得进展"), (0, "未取得进展")]:
            s = Station()
            s.initialize((60, 0), 0)
            s.start(0, 200)
            for i in range(230):
                now = i*.05
                s.receive(frame(200 + (drift if i > 10 else 0), 0), now)
                if i > 3:
                    s.step(now, 0)
                if not s.active:
                    break
            self.assertFalse(s.active)
            self.assertTrue(reason in s.status or "中断" in s.status)

    def test_initialize_close_to_station_preserves_clearance(self):
        s = Station()
        s.initialize((9, -37), 4)
        s.start(0, 101)
        for i, (cm, angle, phase) in enumerate([(101, 15, "approach"), (100, 15, "align"),
                                                (21, -37, "final")]):
            s.receive(frame(cm, angle), i * .05)
            self.assertNotEqual(s.step(i * .05, 4), "STOP")
            self.assertEqual(s.phase, phase)
        s.receive(frame(20, -37), .15)
        self.assertEqual(s.step(.16, 4), "STOP")
        self.assertFalse(s.active)
        self.assertEqual(s.telemetry(.16, 4)["homeStopCm"], 20)

    def test_each_valid_frame_immediately_replaces_previous_fix(self):
        s = Station()
        for i, fix in enumerate([(52, 179), (54, -179), (200, 0), (9, 180)]):
            now = i * .05
            s.receive(frame(*fix), now)
            self.assertEqual(s.fix(now), fix)
            self.assertEqual(s.telemetry(now, 0)["homeDistanceCm"], fix[0])
        self.assertIsNone(s.fix(now + .36))
        for invalid in [(0, 0), (65535, 0), (10, 181)]:
            s.receive(frame(*invalid), 1.)
            self.assertIsNone(s.fix(1.))

    def test_motor_renews_before_expiry_without_stop_or_reverse(self):
        uart = MemoryTransport()
        clock = FakeClock()
        motor = MotorController(MotorConfig(enabled=True), transport=uart, clock=clock)
        motor.drive_home(Motion.TURN_LEFT, 180)
        sent = len(uart.writes)
        motor.drive_home(Motion.TURN_LEFT, 180)
        self.assertEqual(len(uart.writes), sent)
        clock.advance(.10)
        motor.drive_home(Motion.TURN_LEFT, 180)
        self.assertEqual(uart.writes[sent:], uart.writes[sent-4:sent])
        self.assertTrue(uart.writes[-1].endswith(b"T0180!"))
        motor.drive_home(Motion.STOP, 180)
        self.assertEqual(motor.motion, Motion.STOP)
        with self.assertRaises(ValueError):
            motor.drive_home(Motion.REVERSE, 180)

    def test_real_command_path_and_interruptions(self):
        for event in ("lease", "disconnect", "cancel", "pause", "obstacle", "estop", "gyro", "no_frames"):
            with self.subTest(event=event):
                clock = FakeClock()
                core = RobotGatewayCore(clock)
                core.configure_runtime(video_available=True, motor_output_enabled=True, boot_mode=GatewayMode.PAUSED)
                core.state.motor_online = core.state.uart_online = core.state.camera_online = True
                core.open_session("pc", "pc", 1)
                def send(n, kind, **kw):
                    return core.handle(envelope("pc", n, kind, kw))
                def feed(cm):
                    for _ in range(5):
                        clock.advance(.04)
                        core.update_uwb(frame(cm, 30))
                        core.gyro.heading = 10
                        core.gyro.last_sample = clock()
                feed(60)
                self.assertEqual(reply_reason(send(2, "home.command", action="init")), "CONTROL_LEASE_REQUIRED")
                send(3, "control.request")
                lease = core.lease.lease_id
                self.assertTrue(send(4,"home.command", action="init", leaseId=lease).state_changed)
                feed(200)
                self.assertTrue(send(5,"home.command", action="start", leaseId=lease).state_changed)
                clock.advance(.01)
                core.update_uwb(frame(200,30))
                self.assertEqual(core.home_motion(False), "FORWARD")
                if event == "lease":
                    clock.advance(.7)
                elif event == "disconnect":
                    core.disconnect("pc")
                elif event == "cancel":
                    send(6,"home.command", action="cancel", leaseId=lease)
                elif event == "pause":
                    send(6,"mode.set", mode="PAUSED", leaseId=lease)
                elif event == "estop":
                    send(6,"safety.estop", active=True)
                elif event == "gyro":
                    core.update_gyro(None,error="offline")
                    self.assertFalse(core.telemetry()["homeInitialized"])
                elif event == "no_frames":
                    send(6,"control.heartbeat", leaseId=lease)
                    clock.advance(.36)
                    core.gyro.last_sample = clock()
                self.assertEqual(core.home_motion(event=="obstacle"),"STOP")
                self.assertFalse(core.station.active)
                self.assertNotEqual(core.state.mode, GatewayMode.RETURNING)
