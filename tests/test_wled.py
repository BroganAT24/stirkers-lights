"""The bridge driving WLED: a fake game's events in, a fake WLED's state out."""

import unittest

from helpers import GAME_START, FakeWled, ManualTimer, game_end, goal, player

import strikers_lights as sl
import wled as wl

RED, GREEN_TEAM = [255, 0, 0], [0, 255, 0]  # Mario, Luigi
WHITE, GREEN = list(wl.WHITE), list(wl.GREEN)


class WledTest(unittest.TestCase):
    def setUp(self):
        self.wled = FakeWled(count=60)
        self.addCleanup(self.wled.close)
        self.timers = []
        self.out = wl.WledOutput(wl.Wled(self.wled.url, timeout=0.5), timer=self.timer)
        self.bridge = sl.Bridge([self.out], linger=30, timer=self.timer, threaded=False)

    def timer(self, delay, fn):
        t = ManualTimer(delay, fn)
        self.timers.append(t)
        return t

    def fire_pending(self):
        """Run the WLED's next step, as its timer would."""
        t = self.timers[-1]
        t.fire()
        return t.delay

    def halves(self):
        s0, s1 = self.wled.seg(0), self.wled.seg(1)
        return (s0["start"], s0["stop"], s0["col"][0], self.wled.effect(0),
                s1["start"], s1["stop"], s1["col"][0], self.wled.effect(1))

    def test_game_start_splits_the_strip_in_the_captains_colours(self):
        self.bridge.handle(GAME_START)
        self.assertEqual(self.halves(), (0, 30, RED, "Solid", 30, 60, GREEN_TEAM, "Solid"))
        self.assertTrue(self.wled.state["on"])
        self.assertEqual([s["id"] for s in self.wled.state["seg"]], [0, 1])  # segment 3 out of the way
        self.assertEqual(self.wled.state["bri"], 90)  # the user's own brightness

    def test_perfect_pass_pulses_green_then_back_to_the_halves(self):
        self.bridge.handle(GAME_START)
        self.bridge.handle({"event": "perfect_pass", "seq": 2, "time": 0, "clock": 5, "side": 0,
                            "passer": player("Mario"), "receiver": None})
        self.assertEqual(self.wled.posts[-1]["tt"], wl.PASS_FADE_IN)
        self.assertEqual((self.wled.seg(0)["col"][0], self.wled.seg(1)["col"][0]), (GREEN, GREEN))
        self.assertEqual(self.fire_pending(), wl.PASS_PULSE_SECONDS)
        self.assertEqual(self.wled.posts[-1]["tt"], wl.PASS_FADE_OUT)
        self.assertEqual(self.halves(), (0, 30, RED, "Solid", 30, 60, GREEN_TEAM, "Solid"))

    def test_goal_is_a_light_show_in_the_scorers_colour(self):
        self.bridge.handle(GAME_START)
        self.bridge.handle(goal(2, 1, [0, 1]))
        self.assertEqual(self.halves(), (0, 30, GREEN_TEAM, "Chase Flash", 30, 60, GREEN_TEAM, "Chase Flash"))
        self.assertEqual(self.fire_pending(), wl.GOAL_SECONDS)
        self.assertEqual(self.halves(), (0, 30, RED, "Solid", 30, 60, GREEN_TEAM, "Solid"))

    def test_super_strike_flashes_white_before_the_show(self):
        self.bridge.handle(GAME_START)
        self.bridge.handle(goal(2, 0, [2, 0], super_strike=True))
        self.assertEqual((self.wled.seg(0)["col"][0], self.wled.state["bri"], self.wled.posts[-1]["tt"]),
                         (WHITE, 255, 0))
        self.assertEqual(self.fire_pending(), wl.SUPER_STRIKE_FLASH_SECONDS)
        self.assertEqual(self.halves()[2:4], (RED, "Chase Flash"))
        self.assertEqual(self.wled.state["bri"], 90)
        self.assertEqual(self.fire_pending(), wl.GOAL_SECONDS)
        self.assertEqual(self.halves()[2:4], (RED, "Solid"))

    def test_a_new_moment_replaces_the_running_one(self):
        self.bridge.handle(GAME_START)
        self.bridge.handle(goal(2, 0, [1, 0]))
        goal_timer = self.timers[-1]
        self.bridge.handle(goal(3, 1, [1, 1]))
        self.assertTrue(goal_timer.cancelled)
        self.assertEqual(self.halves()[2], GREEN_TEAM)

    def test_game_end_is_a_light_show_for_the_winner_then_everything_goes_back(self):
        self.bridge.handle(GAME_START)
        self.bridge.handle(goal(2, 0, [1, 0]))
        self.bridge.handle(game_end(3, 0, [1, 0]))
        self.assertEqual(self.halves(), (0, 30, RED, "Fireworks Starburst", 30, 60, RED, "Fireworks Starburst"))
        self.assertEqual(self.timers[-1].delay, 30)  # the bridge's linger, not a WLED step
        self.timers[-1].fire()
        self.assertEqual(self.wled.state["on"], False)
        self.assertEqual(self.wled.state["bri"], 90)
        self.assertEqual([(s["id"], s["start"], s["stop"], s["fx"]) for s in self.wled.state["seg"]],
                         [(0, 0, 60, 2), (3, 10, 20, 1)])

    def test_draw_goes_back_to_the_halves(self):
        self.bridge.handle(GAME_START)
        self.bridge.handle(goal(2, 0, [1, 0]))
        self.bridge.handle(game_end(3, -1, [1, 1]))
        self.assertEqual(self.halves(), (0, 30, RED, "Solid", 30, 60, GREEN_TEAM, "Solid"))

    def test_quit_puts_the_lights_back_at_once(self):
        self.bridge.handle(GAME_START)
        self.bridge.handle(goal(2, 0, [1, 0]))
        self.bridge.handle(game_end(3, -1, [1, 0], reason="quit"))
        self.assertEqual([s["id"] for s in self.wled.state["seg"]], [0, 3])
        self.assertTrue(self.timers[-1].cancelled)
        self.timers[-1].fire()  # the goal show's end must not come back after the restore
        self.assertEqual([s["id"] for s in self.wled.state["seg"]], [0, 3])

    def test_missing_effects_fall_back_to_solid(self):
        self.wled.EFFECTS = ["Solid", "Blink"]
        self.bridge.handle(GAME_START)
        self.bridge.handle(goal(2, 0, [1, 0]))
        self.assertEqual(self.halves()[3], "Solid")

    def test_unreachable_wled_does_not_raise(self):
        out = wl.WledOutput(wl.Wled("127.0.0.1:1", timeout=0.2), timer=self.timer)
        bridge = sl.Bridge([out], timer=self.timer, threaded=False)
        for event in (GAME_START, goal(2, 0, [1, 0]), game_end(3, 0, [1, 0])):
            bridge.handle(event)

    def test_hexy_and_wled_together_on_their_own_threads(self):
        from helpers import FakeHexy
        import hexy as hx
        hexy = FakeHexy()
        self.addCleanup(hexy.server.server_close)
        self.addCleanup(hexy.server.shutdown)
        bridge = sl.Bridge([hx.HexyOutput(hx.Hexy(hexy.url), sleep=lambda s: None),
                            wl.WledOutput(wl.Wled(self.wled.url), timer=self.timer)],
                           timer=self.timer)
        for event in (GAME_START, goal(2, 0, [1, 0]), game_end(3, 0, [1, 0], reason="quit")):
            bridge.handle(event)
        bridge.shutdown()  # waits for both workers
        self.assertEqual(hexy.mode, "CLOCK")
        self.assertEqual(hexy.gets("/scoreboard/p1/inc"), ["/scoreboard/p1/inc"])
        self.assertEqual([s["id"] for s in self.wled.state["seg"]], [0, 3])
        chase = self.wled.EFFECTS.index("Chase Flash")
        self.assertTrue(any(s.get("fx") == chase for p in self.wled.posts for s in p.get("seg", [])))


if __name__ == "__main__":
    unittest.main()
