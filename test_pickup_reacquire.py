"""Fresh near-ball reacquisition after pickup/search; no real UART or GPIO."""
import unittest

from zmotord_uart import MotorConfig, MotorController, Motion
from test_zmotord_uart import FakeClock, MemoryTransport
import test_pickup_sensor as sensor_tests


class PickupReacquireTests(unittest.TestCase):
    def completed(self):
        clock = FakeClock()
        clock.now = 100.0
        controller = MotorController(MotorConfig(enabled=True), MemoryTransport(), clock)
        controller.update("CENTER", .05, .5, .85, observation_time=clock.now)
        clock.advance(.8)
        controller.finish_pickup()
        return controller, clock

    def search(self, controller, clock):
        controller.update("LOST", observation_time=clock.now)
        clock.advance(2.01)
        self.assertEqual(controller.update("LOST", observation_time=clock.now), Motion.TURN_LEFT)
        return controller._pickup_search_observe_after

    def near(self, controller, stamp, x=.407, bottom=.99, area=.1384):
        return controller.update("CENTER", area, x, bottom, observation_time=stamp)

    def test_reproduces_log_geometry_and_collects_new_bottom_ball_after_search(self):
        controller, clock = self.completed()
        observe_after = self.search(controller, clock)
        clock.now = observe_after + .01
        self.assertEqual(self.near(controller, clock.now), Motion.FORWARD)
        self.assertTrue(controller.pickup_active)
        self.assertIsNone(controller._pickup_search_observe_after)

    def test_continuously_visible_same_near_ball_still_cannot_repeat(self):
        controller, clock = self.completed()
        for _ in range(20):
            clock.advance(.2)
            self.assertEqual(self.near(controller, clock.now), Motion.STOP)
        self.assertTrue(controller._pickup_consumed)
        self.assertFalse(controller.pickup_active)

    def test_short_loss_without_search_does_not_rearm(self):
        controller, clock = self.completed()
        controller.update("LOST", observation_time=clock.now)
        clock.advance(1.99)
        controller.update("LOST", observation_time=clock.now)
        self.assertEqual(self.near(controller, clock.now), Motion.STOP)
        self.assertTrue(controller._pickup_consumed)

    def test_turn_settling_old_or_missing_frames_cannot_rearm(self):
        controller, clock = self.completed()
        observe_after = self.search(controller, clock)
        clock.advance(.1)
        self.assertEqual(self.near(controller, clock.now), Motion.STOP)
        self.assertTrue(controller._pickup_consumed)
        clock.now = observe_after + .1
        for stamp in (observe_after - .01, observe_after, None):
            self.assertEqual(self.near(controller, stamp), Motion.STOP)
            self.assertTrue(controller._pickup_consumed)
        self.assertEqual(self.near(controller, clock.now), Motion.FORWARD)

    def test_lower_half_below_pickup_threshold_still_tracks_without_collecting(self):
        controller, clock = self.completed()
        clock.now = self.search(controller, clock) + .01
        self.assertEqual(self.near(controller, clock.now, x=.5, bottom=.65), Motion.FORWARD)
        self.assertFalse(controller.pickup_active)

    def test_off_center_new_near_ball_still_aligns_before_pickup(self):
        controller, clock = self.completed()
        clock.now = self.search(controller, clock) + .01
        self.assertEqual(self.near(controller, clock.now, x=.8), Motion.TURN_RIGHT)
        self.assertFalse(controller.pickup_active)

    def test_too_close_or_unconfirmed_target_does_not_rearm(self):
        controller, clock = self.completed()
        clock.now = self.search(controller, clock) + .01
        self.assertEqual(self.near(controller, clock.now, area=1), Motion.STOP)
        self.assertTrue(controller._pickup_consumed)
        self.assertEqual(controller.update("LOST", observation_time=clock.now,
                                           candidate_visible=True), Motion.STOP)
        self.assertTrue(controller._pickup_consumed)

    def test_external_stop_clears_pending_search_rearm(self):
        controller, clock = self.completed()
        self.search(controller, clock)
        controller.stop()
        self.assertIsNone(controller._pickup_search_observe_after)
        self.assertFalse(controller.pickup_active)

    def test_upper_frame_rearm_and_next_completion_do_not_keep_old_search_permission(self):
        controller, clock = self.completed()
        clock.now = self.search(controller, clock) + .01
        self.near(controller, clock.now, x=.5, bottom=.65)
        self.assertIsNone(controller._pickup_search_observe_after)
        clock.advance(.1)
        self.near(controller, clock.now)
        self.assertTrue(controller.pickup_active)
        controller.finish_pickup()
        clock.advance(.1)
        self.assertEqual(self.near(controller, clock.now), Motion.STOP)
        self.assertTrue(controller._pickup_consumed)

    def test_gateway_feedback_tail_then_search_then_new_near_ball_starts_new_cycle(self):
        records = sensor_tests.PickupSensorRuntimeTests().run_ticks([
            (.1, 1, 1, 100.05, None), (.75, 0, 1, 100.05, None),
            (.1, 0, 1, 100.05, "lost"), (2.01, 0, 1, 100.05, "lost"),
            (.1, 0, 1, 100.05, "candidate"), (.6, 0, 1, 100.05, None),
            (.5, 0, 1, 100.05, None),
        ])
        self.assertEqual(records[2]["pickupResult"], "COLLECTED")
        self.assertEqual(records[-2]["motion"], "STOP")
        self.assertEqual(records[-1]["motion"], "FORWARD")
        self.assertEqual(records[-1]["taskMode"], "PICKUP")
        self.assertEqual(records[-1]["pickupResult"], "WAITING")


if __name__ == "__main__":
    unittest.main()
