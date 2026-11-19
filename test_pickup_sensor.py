"""IR feedback tests: simulated GPIO/clock/UART only; never touch hardware."""
import sys
import unittest
from unittest.mock import Mock, patch

from robot_gateway.core import GatewayMode, GatewayMotion, RobotGatewayCore, TaskMode
from robot_gateway.pickup_sensor import (
    InfraredDebouncer, InfraredReader, InfraredSample, InfraredSampler, PickupFeedback,
)
from robot_gateway.runtime import RobotRuntime, RuntimeSettings, TrackingObservation
from test_robot_gateway import envelope, reply_reason
from test_zmotord_uart import FakeClock, MemoryTransport
from zmotord_uart import MotorConfig, MotorController


class InfraredTests(unittest.TestCase):
    def test_debounce_noise_and_latch_a_pulse_until_motor_reads_it(self):
        debounce = InfraredDebouncer()
        self.assertIsNone(debounce.feed(0, 100).level)
        self.assertEqual(debounce.feed(0, 100.02).level, 0)
        debounce.feed(1, 100.1)
        self.assertEqual(debounce.feed(0, 100.11).event_sequence, 0)
        debounce.feed(1, 100.2)
        high = debounce.feed(1, 100.22)
        self.assertEqual((high.level, high.event_sequence, high.event_at), (1, 1, 100.2))
        debounce.feed(0, 100.23)
        low = debounce.feed(0, 100.25)
        self.assertEqual((low.level, low.event_sequence, low.event_at), (0, 1, 100.2))
        self.assertEqual(debounce.feed(0, 101).event_sequence, 1)

    def test_boot_high_is_not_a_collection_and_needs_low_then_new_high(self):
        d = InfraredDebouncer()
        d.feed(1, 100)
        self.assertEqual(d.feed(1, 100.02).event_sequence, 0)
        d.feed(0, 100.1)
        d.feed(0, 100.12)
        d.feed(1, 100.2)
        self.assertEqual(d.feed(1, 100.22).event_sequence, 1)

    def test_invalid_levels_and_debounce(self):
        with self.assertRaises(ValueError):
            InfraredDebouncer().feed(2, 100)
        for delay in (0, .3, float("nan")):
            with self.assertRaises(ValueError):
                InfraredDebouncer(delay)

    def test_reader_only_claims_input_and_releases_on_close(self):
        gpio = Mock()
        gpio.gpiochip_open.return_value = 42
        gpio.gpio_read.return_value = 1
        with patch.dict(sys.modules, {"lgpio": gpio}):
            reader = InfraredReader(4)
            gpio.gpio_claim_input.assert_called_once_with(42, 4, gpio.SET_PULL_DOWN)
            self.assertEqual(reader.read(), 1)
            reader.close()
            reader.close()
        gpio.gpiochip_close.assert_called_once_with(42)
        gpio.gpio_claim_output.assert_not_called()
        gpio.gpio_write.assert_not_called()

    def test_reader_claim_failure_releases_handle(self):
        gpio = Mock()
        gpio.gpiochip_open.return_value = 42
        gpio.gpio_claim_input.side_effect = RuntimeError("busy")
        with patch.dict(sys.modules, {"lgpio": gpio}), self.assertRaises(RuntimeError):
            InfraredReader()
        gpio.gpiochip_close.assert_called_once_with(42)

    def test_sampler_failure_is_visible_and_closes_reader(self):
        reader = Mock()
        reader.read.side_effect = RuntimeError("read failed")
        sampler = InfraredSampler(reader_factory=lambda pin: reader, clock=lambda: 100)
        sampler._loop()
        self.assertIn("read failed", sampler.snapshot().error)
        self.assertIsNone(sampler.snapshot().level)
        reader.close.assert_called_once()

    def test_sampler_releases_reader_on_normal_shutdown(self):
        reader = Mock()
        reader.read.return_value = 0
        sampler = InfraredSampler(reader_factory=lambda pin: reader, clock=lambda: 100)
        with patch.object(sampler._stop, "wait", side_effect=lambda _: sampler._stop.set()):
            sampler._loop()
        reader.close.assert_called_once()


class FeedbackGuardTests(unittest.TestCase):
    def test_only_new_in_cycle_edges_count_even_after_level_returns_low(self):
        guard = PickupFeedback()
        low = InfraredSample(0, 100, 4, 99, None)
        self.assertEqual(guard.begin(low, 100), "WAITING")
        self.assertEqual(guard.step(InfraredSample(0, 100.1, 4, 99, None), 100.1), "WAITING")
        self.assertEqual(guard.step(InfraredSample(1, 100.1, 5, 99.99, None), 100.1), "WAITING")
        self.assertEqual(guard.step(InfraredSample(0, 100.2, 6, 100.12, None), 100.2), "TRIGGERED")
        self.assertEqual(guard.step(InfraredSample(0, 100.949, 7, 100.6, None), 100.949), "SETTLING")
        self.assertEqual(guard.completion_deadline, 100.95)
        self.assertEqual(guard.step(InfraredSample(0, 100.95, 7, 100.6, None), 100.95), "COLLECTED")

    def test_stale_future_error_stuck_high_and_timeout_fail_closed(self):
        guard = PickupFeedback()
        self.assertEqual(guard.begin(InfraredSample(1, 100, error=None), 100), "SENSOR_BLOCKED")
        self.assertEqual(guard.begin(InfraredSample(0, 100, error=None), 100), "WAITING")
        for sample in (InfraredSample(0, 99, error=None), InfraredSample(0, 101, error=None),
                       InfraredSample(0, 100, error="GPIO_ERROR")):
            self.assertEqual(guard.step(sample, 100), "SENSOR_ERROR")
        self.assertEqual(guard.step(InfraredSample(1, 105, 1, 104.99, None), 105), "TIMEOUT")
        guard.reset()
        self.assertIsNone(guard.started_at)
        self.assertIsNone(guard.completion_deadline)


class PickupSensorSettingsTests(unittest.TestCase):
    def test_concurrent_safety_or_task_cancellation_cannot_be_reported_as_success(self):
        for emergency in (False, True):
            core = RobotGatewayCore()
            core.state.mode = GatewayMode.EMERGENCY_STOP if emergency else GatewayMode.PAUSED
            core.state.emergency_stop = emergency
            core.state.task_mode = TaskMode.TRACKING
            self.assertEqual(core.finish_pickup_feedback("COLLECTED"), "CANCELLED")
            self.assertEqual(core.state.pickup_result, "CANCELLED")
            self.assertEqual(core.state.mode, GatewayMode.EMERGENCY_STOP if emergency else GatewayMode.PAUSED)

    def test_opt_in_defaults_and_environment(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(RuntimeSettings.from_environment().pickup_sensor_enabled)
        with patch.dict("os.environ", {"TENNIS_PICKUP_SENSOR_ENABLE": "1",
                                       "TENNIS_MODE_GPIO_ENABLE": "1"}, clear=True):
            settings = RuntimeSettings.from_environment()
        self.assertTrue(settings.pickup_sensor_enabled)
        self.assertEqual(settings.pickup_sensor_pin, 4)
        self.assertEqual(settings.pickup_sensor_timeout_seconds, 5)

    def test_reject_bad_config_or_shared_pins(self):
        for kwargs in ({"pickup_sensor_pin": 14}, {"pickup_sensor_pin": 28},
                       {"pickup_sensor_pin": 17}, {"pickup_sensor_pin": 23},
                       {"pickup_sensor_pin": 24}, {"pickup_sensor_timeout_seconds": 5.1},
                       {"pickup_sensor_debounce_seconds": 0}, {"mode_gpio_enabled": False}):
            config = {"pickup_sensor_enabled": True, "mode_gpio_enabled": True, **kwargs}
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                RuntimeSettings(**config).validate()

    def test_manual_pickup_requires_lease_and_ready_low_sensor(self):
        core = RobotGatewayCore()
        core.configure_runtime(video_available=False, motor_output_enabled=False,
                               mode_gpio_enabled=True, pickup_sensor_enabled=True,
                               boot_mode=GatewayMode.PAUSED)
        core.open_session("test", "test", 1)
        payload = {"taskMode": "PICKUP"}
        self.assertEqual(reply_reason(core.handle(envelope("test", 2, "task_mode.set", payload))),
                         "CONTROL_LEASE_REQUIRED")
        core.handle(envelope("test", 3, "control.request"))
        payload["leaseId"] = core.lease.lease_id
        self.assertEqual(reply_reason(core.handle(envelope("test", 4, "task_mode.set", payload))),
                         "PICKUP_SENSOR_NOT_READY")
        core.update_pickup_sensor(online=True, level=0)
        self.assertIsNone(reply_reason(core.handle(envelope("test", 5, "task_mode.set", payload))))
        self.assertEqual(core.state.task_mode, TaskMode.PICKUP)


class PickupSensorRuntimeTests(unittest.TestCase):
    def run_ticks(self, transitions, mode=GatewayMode.AUTO, initial_level=0):
        clock = FakeClock()
        clock.now = 100.0
        core = RobotGatewayCore(clock=clock)
        runtime = RobotRuntime(core, RuntimeSettings(
            motor_output_enabled=True, mode_gpio_enabled=True,
            pickup_sensor_enabled=True, boot_mode=GatewayMode.PAUSED,
        ))
        core.state.mode = mode
        core.state.camera_online = True
        if mode is not GatewayMode.AUTO:
            core.state.task_mode = TaskMode.PICKUP
        controller = MotorController(MotorConfig(enabled=True), MemoryTransport(), clock)
        sensor = [InfraredSample(initial_level, clock.now, error=None)]
        runtime._pickup_sampler = Mock()
        runtime._pickup_sampler.snapshot.side_effect = lambda: sensor[0]
        def observation():
            runtime._set_observation(TrackingObservation(position="CENTER", area_ratio=.05,
                target_x=.5, target_bottom=.8, captured_at=clock.now, valid=True))
        observation()
        records = []
        def step(_):
            records.append({**core.telemetry(), "active": controller.pickup_active,
                            "drive_deadline": controller._bottom_exit_deadline,
                            "collector_deadline": controller._pickup_open_deadline})
            index = len(records) - 1
            if index == len(transitions):
                runtime._stop_event.set()
                return
            delay, level, seq, event_at, action = transitions[index]
            clock.advance(delay)
            sensor[0] = InfraredSample(level, clock.now, seq, event_at, None)
            observation()
            if action == "stale":
                sensor[0] = InfraredSample(0, clock.now - 1, error=None)
            elif action == "error":
                sensor[0] = InfraredSample(error="READ_FAILED", captured_at=clock.now)
            elif action == "camera":
                runtime._set_observation(TrackingObservation(valid=False))
            elif action in ("lost", "candidate"):
                runtime._set_observation(TrackingObservation(position="LOST", captured_at=clock.now,
                    valid=True, candidate_visible=action == "candidate"))
            elif action == "emergency":
                core.state.emergency_stop = True
                core.state.mode = GatewayMode.EMERGENCY_STOP
                core.state.task_mode = TaskMode.TRACKING
            elif action == "paused":
                core.state.mode = GatewayMode.PAUSED
                core.state.task_mode = TaskMode.TRACKING
            elif action == "obstacle":
                runtime._obstacle_sampler = Mock()
                runtime._obstacle_guard.step = Mock(return_value=("STOP", "OBSTACLE STOP"))
        with patch("zmotord_uart.MotorController.from_environment", return_value=controller), \
             patch("robot_gateway.runtime.time.monotonic", side_effect=clock), \
             patch.object(runtime._stop_event, "wait", side_effect=step):
            runtime._motor_loop()
        self.assertIsNone(core.state.runtime_error)
        return records

    def test_feedback_stops_before_three_seconds_and_does_not_repeat_same_ball(self):
        records = self.run_ticks([
            (.1, 1, 1, 100.05, None), (.749, 0, 2, 100.5, None),
            (.001, 0, 2, 100.5, None), (.1, 1, 3, 100.9, None),
            (.1, 0, 3, 100.9, None),
        ])
        self.assertEqual(records[0]["taskMode"], "PICKUP")
        self.assertEqual(records[0]["drive_deadline"], 103)
        self.assertEqual(records[0]["collector_deadline"], 105)
        for record in records[1:3]:
            self.assertEqual(record["motion"], "FORWARD")
            self.assertEqual(record["taskMode"], "PICKUP")
            self.assertEqual(record["pickupResult"], "SETTLING")
            self.assertAlmostEqual(record["drive_deadline"], 100.85)
        for record in records[3:]:
            self.assertEqual(record["motion"], "STOP")
            self.assertEqual(record["taskMode"], "TRACKING")
            self.assertEqual(record["pickupResult"], "COLLECTED")
            self.assertFalse(record["active"])

    def test_short_high_already_returned_low_is_not_lost(self):
        records = self.run_ticks([(.1, 0, 1, 100.05, None), (.75, 0, 1, 100.05, None)])
        self.assertEqual(records[1]["pickupResult"], "SETTLING")
        result = records[2]
        self.assertEqual(result["pickupResult"], "COLLECTED")

    def test_stuck_high_blocks_entry_until_clear_and_does_not_claim_success(self):
        records = self.run_ticks([(.1, 1, 0, -1, None), (.1, 0, 0, -1, None)], initial_level=1)
        for record in records[:2]:
            self.assertEqual(record["motion"], "STOP")
            self.assertEqual(record["taskMode"], "TRACKING")
            self.assertNotEqual(record["pickupResult"], "COLLECTED")
        self.assertEqual(records[-1]["taskMode"], "PICKUP")

    def test_three_seconds_only_stops_chassis_five_second_timeout_is_not_success(self):
        records = self.run_ticks([(3.1, 0, 0, -1, None), (1, 0, 0, -1, None),
                                  (.9, 0, 0, -1, None)])
        for record in records[1:3]:
            self.assertEqual(record["motion"], "STOP")
            self.assertEqual(record["taskMode"], "PICKUP")
            self.assertEqual(record["pickupResult"], "WAITING")
        self.assertEqual(records[-1]["pickupResult"], "TIMEOUT")
        self.assertEqual(records[-1]["mode"], "PAUSED")
        self.assertEqual(records[-1]["taskMode"], "TRACKING")

    def test_read_failure_or_stale_sample_cancels_collection_and_pauses(self):
        for action in ("stale", "error"):
            with self.subTest(action=action):
                record = self.run_ticks([(.1, 0, 0, -1, action)])[1]
                self.assertEqual(record["pickupResult"], "SENSOR_ERROR")
                self.assertEqual(record["mode"], "PAUSED")
                self.assertEqual(record["motion"], "STOP")
                self.assertEqual(record["taskMode"], "TRACKING")

    def test_external_safety_precedes_simultaneous_feedback(self):
        for action in ("camera", "emergency", "paused", "obstacle"):
            with self.subTest(action=action):
                record = self.run_ticks([(.1, 1, 1, 100.05, action)])[1]
                self.assertFalse(record["active"])
                self.assertEqual(record["motion"], "STOP")
                self.assertEqual(record["taskMode"], "TRACKING")
                self.assertNotEqual(record["pickupResult"], "COLLECTED")
                self.assertEqual(record["pickupResult"], "CANCELLED")

    def test_external_safety_cancels_the_post_trigger_tail_immediately(self):
        for action in ("camera", "emergency", "paused", "obstacle", "stale", "error"):
            with self.subTest(action=action):
                record = self.run_ticks([(.1, 1, 1, 100.05, None),
                                         (.1, 0, 1, 100.05, action)])[2]
                self.assertEqual(record["motion"], "STOP")
                self.assertEqual(record["taskMode"], "TRACKING")
                self.assertNotEqual(record["pickupResult"], "COLLECTED")

    def test_trigger_just_before_drive_limit_finishes_full_750ms_tail(self):
        records = self.run_ticks([(2.9, 1, 1, 102.85, None), (.749, 0, 1, 102.85, None),
                                  (.001, 0, 1, 102.85, None)])
        self.assertEqual(records[2]["motion"], "FORWARD")
        self.assertAlmostEqual(records[2]["drive_deadline"], 103.65)
        self.assertEqual(records[3]["motion"], "STOP")
        self.assertEqual(records[3]["pickupResult"], "COLLECTED")

    def test_late_trigger_holds_collector_but_never_restarts_stopped_chassis(self):
        records = self.run_ticks([(3.1, 0, 0, -1, None), (.1, 1, 1, 103.15, None),
                                  (.75, 0, 1, 103.15, None)])
        for record in records[1:]:
            self.assertEqual(record["motion"], "STOP")
        self.assertEqual(records[2]["taskMode"], "PICKUP")
        self.assertEqual(records[3]["pickupResult"], "COLLECTED")

    def test_five_second_safety_cap_still_interrupts_late_trigger_tail(self):
        records = self.run_ticks([(4.8, 1, 1, 104.75, None), (.2, 0, 1, 104.75, None)])
        self.assertEqual(records[1]["pickupResult"], "SETTLING")
        self.assertEqual(records[2]["pickupResult"], "TIMEOUT")
        self.assertEqual(records[2]["mode"], "PAUSED")

    def test_manual_and_paused_pickup_also_finish_from_feedback(self):
        for mode in (GatewayMode.MANUAL, GatewayMode.PAUSED):
            with self.subTest(mode=mode):
                records = self.run_ticks([(.1, 1, 1, 100.05, None),
                                          (.75, 0, 1, 100.05, None)], mode=mode)
                self.assertEqual(records[1]["taskMode"], "PICKUP")
                self.assertEqual(records[1]["pickupResult"], "SETTLING")
                record = records[2]
                self.assertEqual(record["pickupResult"], "COLLECTED")
                self.assertEqual(record["taskMode"], "TRACKING")
                self.assertEqual(record["motion"], "STOP")


if __name__ == "__main__":
    unittest.main()
