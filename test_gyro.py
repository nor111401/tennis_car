"""Relative heading regression tests. All samples, GPIO state and time are simulated."""
import struct
import unittest
from unittest.mock import Mock, patch

from robot_gateway.gyro import RelativeHeading, configure, read_fifo
from robot_gateway.core import GatewayMode, RobotGatewayCore
from test_robot_gateway import FakeClock, envelope, reply_reason


UP = (0, .8, .6)
BIAS = (-2, .2, 1.7)
STILL = (UP, BIAS)


class GyroTests(unittest.TestCase):
    @patch("robot_gateway.gyro.time.sleep")
    def test_chip_identity_and_address_before_writes(self, _):
        for ids, address, model in [([0x70], 0x68, "MPU6500"),
                                   ([OSError(), 0x68], 0x69, "MPU6050")]:
            bus = Mock()
            bus.read_byte_data.side_effect = [*ids, 0x10]
            self.assertEqual(configure(bus), (address, model))
            self.assertTrue(all(c.args[0] == address for c in bus.write_byte_data.call_args_list))
            bus.write_byte_data.assert_any_call(address, 0x1B, 24)
            bus.read_byte_data.assert_called_with(address, 0x3A)
        bus = Mock()
        bus.read_byte_data.side_effect = [0x30, 0x71]
        with self.assertRaises(OSError):
            configure(bus)
        bus.write_byte_data.assert_not_called()

    def test_signed_burst_and_scale(self):
        bus = Mock()
        packet = struct.pack(">6h", -8192, 0, 16384, -164, 0, 1640)
        bus.read_byte_data.return_value = 0
        bus.read_i2c_block_data.side_effect = [bytes([0,36]), packet * 2, packet]
        samples = read_fifo(bus, 0x69)
        self.assertEqual(len(samples), 3)
        for accel, rates in samples:
            self.assertEqual(accel, (-.5, 0, 1))
            self.assertAlmostEqual(rates[0], -10)
            self.assertAlmostEqual(rates[2], 100)
        bus.read_i2c_block_data.side_effect = [bytes([2,0])]
        with self.assertRaises(OSError):
            read_fifo(bus, 0x69)

    def test_count_nack_retries_without_replaying_fifo_data(self):
        bus = Mock()
        fault = OSError(121, "Remote I/O error")
        bus.read_byte_data.return_value = 0
        bus.read_i2c_block_data.side_effect = [fault, bytes([0, 12]), bytes(12)]
        self.assertEqual(len(read_fifo(bus, 0x68)), 1)
        bus.read_i2c_block_data.side_effect = [bytes([0, 12]), fault]
        with self.assertRaisesRegex(OSError, "FIFO sample read"):
            read_fifo(bus, 0x68)
        bus.read_i2c_block_data.side_effect = [fault] * 3
        with self.assertRaisesRegex(OSError, "FIFO count read"):
            read_fifo(bus, 0x68)

    def test_buffered_turn_after_host_delay(self):
        clock = FakeClock()
        core = RobotGatewayCore(clock)
        core.gyro.heading = 0.
        core.gyro.auto_zero = False
        core.gyro.last_sample = clock()
        core.gyro.previous_rate = 100.
        core.station.initialize((10, 30), 0)
        clock.advance(.4)
        for i in range(20):
            core.update_gyro(((0,0,1), (0,0,-100)), captured_at=clock()-(19-i)*.02)
        self.assertIsNotNone(core.station.reference)
        self.assertAlmostEqual(core.gyro.heading, 40)
        core.update_gyro(None, error="gyro FIFO overflow")
        self.assertIsNone(core.station.reference)
        self.assertIn("FIFO overflow", core.station.status)

    def setUp(self):
        self.g = RelativeHeading()
        self.t = 0

    def feed(self, seconds, rate=0, accel=UP, parked=True):
        gyro = tuple(b - rate*u for b, u in zip(BIAS, UP))
        for _ in range(round(seconds * 100)):
            self.t += .01
            self.g.observe((accel, gyro), self.t, parked, model="MPU6500")

    def test_tilted_module_bias_translation_and_both_turns(self):
        self.feed(2.1)
        self.assertAlmostEqual(self.g.heading, 0, places=6)
        self.feed(.5, accel=(.8, .8, .6), parked=False)
        self.assertAlmostEqual(self.g.heading, 0, places=6)
        self.feed(1., 90, parked=False)
        self.feed(.1)
        self.assertAlmostEqual(self.g.heading, 90, places=6)
        self.feed(2., -90)
        self.feed(.1)
        self.assertAlmostEqual(self.g.heading, 270, places=6)
        self.g.start(self.t)
        self.feed(2.1)
        self.assertAlmostEqual(self.g.heading, 0, places=6)

    def test_motion_and_insufficient_still_time_prevent_zero(self):
        self.feed(3, parked=False)
        self.feed(1.8)
        self.feed(.1, 35)
        self.feed(1.8)
        self.assertIsNone(self.g.heading)
        self.feed(.4)
        self.assertAlmostEqual(self.g.heading, 0, places=6)
        self.g.start(self.t)
        self.feed(16, 45)
        self.assertFalse(self.g.running)
        self.assertIn("重试", self.g.status)

    def test_gap_and_sensor_failure_require_new_reference(self):
        self.feed(2.1)
        for failure in ("gap", "I/O"):
            if failure == "I/O":
                self.g.observe(None, self.t, True, error=failure)
            self.t += 1
            self.assertIsNone(self.g.telemetry(self.t)["relativeHeadingDeg"])
            self.feed(3)
            self.assertIsNone(self.g.heading)
            self.g.start(self.t)
            self.feed(2.1)
            self.assertAlmostEqual(self.g.heading, 0, places=6)

    def test_authority_expiry_and_legacy_command(self):
        clock = FakeClock()
        core = RobotGatewayCore(clock)
        core.configure_runtime(video_available=False, motor_output_enabled=False, boot_mode=GatewayMode.PAUSED)
        core.open_session("pc", "pc", 1)
        core.update_gyro(STILL)
        def send(n, kind, **payload):
            return core.handle(envelope("pc", n, kind, payload))
        self.assertEqual(reply_reason(send(2, "gyro.calibrate", active=True)), "CONTROL_LEASE_REQUIRED")
        send(3, "control.request")
        lease = core.lease.lease_id
        self.assertTrue(reply_reason(send(4, "compass.calibrate", active=True, leaseId=lease)))
        self.assertTrue(send(5, "gyro.calibrate", active=True, leaseId=lease).state_changed)
        self.assertEqual(reply_reason(send(6, "mode.set", mode="MANUAL", leaseId=lease)), "CALIBRATION_ACTIVE")
        self.assertEqual(core.telemetry()["motion"], "STOP")
        clock.advance(.7)
        core.tick()
        self.assertFalse(core.telemetry()["gyroCalibrating"])
