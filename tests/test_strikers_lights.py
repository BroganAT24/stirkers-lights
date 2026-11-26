"""End to end: a fake game's event stream in, a fake Hexy's HTTP requests out."""

import json
import socket
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import strikers_lights as sl  # noqa: E402


class FakeHexy:
    """Records requests and behaves like the firmware's scoreboard (modes/scoreboard.cpp)."""

    def __init__(self):
        self.requests = []
        self.mode = "CLOCK"
        self.board = {"p1_score": 0, "p2_score": 0, "p1_color": "0x00ffff", "p2_color": "0xa0ffff",
                      "play_till": 11, "win_by_two": True, "state": "NOT_STARTED"}
        hexy = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                path = urlsplit(self.path).path
                hexy.requests.append(("GET", path, {}))
                if path == "/settings":
                    return self._reply({"mode": hexy.mode})
                b = hexy.board
                if path.startswith("/scoreboard/p"):
                    _, _, player, step = path.split("/")
                    key = f"{player}_score"
                    b[key] = b[key] + 1 if step == "inc" else max(b[key] - 1, 0)
                    hexy.check_winner()
                self._reply(dict(b))

            def do_POST(self):
                url = urlsplit(self.path)
                params = dict(parse_qsl(url.query))
                hexy.requests.append(("POST", url.path, params))
                b = hexy.board
                if url.path == "/settings" and "mode" in params:
                    hexy.mode = params["mode"]
                elif url.path == "/scoreboard/create_game":
                    b.update(play_till=int(params["play_till"]), win_by_two=params["win_by_two"] == "true",
                             p1_score=0, p2_score=0, state="PLAYING")
                elif url.path == "/scoreboard":
                    for k in ("p1_color", "p2_color"):
                        if k in params:
                            b[k] = params[k]
                    if "play_till" in params:
                        b["play_till"] = int(params["play_till"])
                    if "win_by_two" in params:
                        b["win_by_two"] = params["win_by_two"] == "true"
                    if "play_till" in params or "win_by_two" in params:
                        hexy.check_winner()
                self._reply(dict(b))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def check_winner(self):
        b = self.board

        def won(mine, theirs):
            return mine >= b["play_till"] and not (b["win_by_two"] and mine - theirs < 2)

        if won(b["p1_score"], b["p2_score"]):
            b["state"] = "P1_WON"
        elif won(b["p2_score"], b["p1_score"]):
            b["state"] = "P2_WON"
        else:
            b["state"] = "PLAYING"

    def posts(self, path=None):
        return [(p, q) for m, p, q in self.requests if m == "POST" and (path is None or p == path)]

    def gets(self, prefix):
        return [p for m, p, q in self.requests if m == "GET" and p.startswith(prefix)]

    def colors(self):
        return [q for p, q in self.posts("/scoreboard") if "p1_color" in q or "p2_color" in q]


class ManualTimer:
    """A restore timer the test fires by hand."""

    def __init__(self, delay, fn):
        self.delay, self.fn, self.started, self.cancelled = delay, fn, False, False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.fn()


def player(character, role="captain", side=0, pad=0):
    return {"character": character, "role": role, "side": side, "pad": pad}


GAME_START = {
    "event": "game_start", "seq": 1, "time": 0, "clock": 0,
    "mode": {"id": 0, "name": "Grudge Match"}, "round": None,
    "stadium": {"id": 0, "name": "The Classic"}, "duration": 300, "online": False,
    "teams": [
        {"side": 0, "captain": {"id": 3, "name": "Mario"}, "sidekick": {"id": 8, "name": "Toad"}, "pads": [0]},
        {"side": 1, "captain": {"id": 2, "name": "Luigi"}, "sidekick": {"id": 4, "name": "Koopa"}, "pads": [1]},
    ],
}


def goal(seq, side, score, super_strike=False):
    return {"event": "goal", "seq": seq, "time": 0, "clock": 10.0 * seq, "side": side,
            "team": {"id": 3, "name": "Mario"}, "scorer": player("Mario", side=side),
            "assist": None, "points": 2 if super_strike else 1, "super_strike": super_strike,
            "one_timer": False, "own_goal": False, "overtime": False, "score": score}


def game_end(seq, winner, score, reason="final_whistle"):
    return {"event": "game_end", "seq": seq, "time": 0, "clock": 300, "reason": reason,
            "winner": winner, "forfeit_side": -1, "overtime": False, "score": score,
            "duration": 300, "teams": [], "pads": []}


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.hexy = FakeHexy()
        self.timers = []

        def timer(delay, fn):
            t = ManualTimer(delay, fn)
            self.timers.append(t)
            return t

        self.bridge = sl.Bridge(sl.Hexy(self.hexy.url), linger=30, timer=timer, sleep=lambda s: None)

    def tearDown(self):
        self.hexy.server.shutdown(); self.hexy.server.server_close()

    def test_game_start_switches_to_a_fresh_scoreboard_in_team_colours(self):
        self.hexy.board.update(p1_score=4, p2_score=2)
        self.bridge.handle({"event": "hello", "version": 1})
        self.bridge.handle(GAME_START)
        b = self.hexy.board
        self.assertEqual(self.hexy.mode, "SCOREBOARD")
        self.assertEqual((b["p1_score"], b["p2_score"], b["state"]), (0, 0, "PLAYING"))
        self.assertEqual((b["p1_color"], b["p2_color"]), ("0x00ffff", "0x60ffff"))
        self.assertEqual(b["play_till"], 99)

    def test_goal_increments_the_scorer_and_flashes_their_half(self):
        self.bridge.handle(GAME_START)
        self.hexy.requests.clear()
        self.bridge.handle(goal(2, 1, [0, 1]))
        self.assertEqual(self.hexy.gets("/scoreboard/p"), ["/scoreboard/p2/inc"])
        self.assertEqual(self.hexy.colors(), [{"p2_color": sl.BLACK}, {"p2_color": "0x60ffff"}] * 4)
        self.assertEqual(self.hexy.board["p2_color"], "0x60ffff")

    def test_super_strike_counts_every_point_and_strobes_the_whole_board(self):
        self.bridge.handle(GAME_START)
        self.hexy.requests.clear()
        self.bridge.handle(goal(2, 0, [2, 0], super_strike=True))
        self.assertEqual(self.hexy.gets("/scoreboard/p"), ["/scoreboard/p1/inc"] * 2)
        colors = self.hexy.colors()
        self.assertEqual(colors[0], {"p1_color": sl.WHITE, "p2_color": sl.WHITE})
        self.assertEqual(colors[1], {"p1_color": "0x00ffff", "p2_color": "0x00ffff"})
        self.assertEqual(colors[-1], {"p1_color": "0x00ffff", "p2_color": "0x60ffff"})

    def test_score_catches_up_and_corrects_down(self):
        self.bridge.handle(GAME_START)
        self.bridge.handle(goal(2, 0, [3, 1]))  # as if two goals were missed
        self.assertEqual((self.hexy.board["p1_score"], self.hexy.board["p2_score"]), (3, 1))
        self.bridge.handle({"event": "overtime", "seq": 3, "time": 0, "clock": 300, "score": [2, 1]})
        self.assertEqual((self.hexy.board["p1_score"], self.hexy.board["p2_score"]), (2, 1))
        self.assertEqual(self.hexy.gets("/scoreboard/p1/dec"), ["/scoreboard/p1/dec"])

    def test_perfect_pass_flashes_the_passing_side_white_once(self):
        self.bridge.handle(GAME_START)
        self.hexy.requests.clear()
        self.bridge.handle({"event": "perfect_pass", "seq": 2, "time": 0, "clock": 5, "side": 1,
                            "passer": player("Luigi", side=1), "receiver": None})
        self.bridge.handle({"event": "perfect_pass", "seq": 3, "time": 0, "clock": 6, "side": -1,
                            "passer": player("Toad", "sidekick", -1, -1), "receiver": None})
        self.assertEqual(self.hexy.colors(), [{"p2_color": sl.WHITE}, {"p2_color": "0x60ffff"}])

    def test_no_flash_only_keeps_score(self):
        bridge = sl.Bridge(sl.Hexy(self.hexy.url), flashes=False, timer=ManualTimer, sleep=lambda s: None)
        bridge.handle(GAME_START)
        self.hexy.requests.clear()
        bridge.handle(goal(2, 0, [1, 0]))
        self.assertEqual(self.hexy.colors(), [])
        self.assertEqual(self.hexy.board["p1_score"], 1)

    def test_game_end_pulses_winner_then_restores_previous_mode_and_settings(self):
        self.bridge.handle(GAME_START)
        self.bridge.handle(goal(2, 1, [0, 1]))
        self.bridge.handle(goal(3, 1, [0, 2]))
        self.bridge.handle(goal(4, 0, [1, 2]))
        self.bridge.handle(game_end(5, 1, [1, 2]))
        self.assertEqual(self.hexy.board["state"], "P2_WON")
        self.assertEqual(self.hexy.mode, "SCOREBOARD")
        self.assertEqual(self.timers[-1].delay, 30)
        self.timers[-1].fire()
        self.assertEqual(self.hexy.mode, "CLOCK")
        b = self.hexy.board
        self.assertEqual((b["p1_color"], b["p2_color"], b["play_till"], b["win_by_two"]),
                         ("0x00ffff", "0xa0ffff", 11, True))
        self.assertFalse(self.bridge.active)

    def test_draw_or_forfeit_by_the_leader_pulses_nobody(self):
        self.bridge.handle(GAME_START)
        self.bridge.handle(goal(2, 0, [1, 0]))
        self.bridge.handle(game_end(3, 1, [1, 0], reason="forfeit"))
        self.assertEqual(self.hexy.board["state"], "PLAYING")

    def test_rematch_during_linger_starts_fresh_and_keeps_original_state(self):
        self.bridge.handle(GAME_START)
        self.bridge.handle(goal(2, 1, [0, 1]))
        self.bridge.handle(game_end(3, 1, [0, 1]))
        self.bridge.handle(dict(GAME_START, seq=4))
        self.assertTrue(self.timers[-1].cancelled)
        self.assertEqual((self.hexy.board["state"], self.hexy.board["p2_score"]), ("PLAYING", 0))
        self.bridge.handle(game_end(5, -1, [0, 0], reason="quit"))
        self.assertEqual(self.hexy.mode, "CLOCK")  # what it was before the first match
        self.assertEqual(self.hexy.board["play_till"], 11)

    def test_joining_mid_match_takes_over_and_catches_up(self):
        self.bridge.handle(goal(7, 0, [2, 1]))
        b = self.hexy.board
        self.assertEqual((self.hexy.mode, b["p1_score"], b["p2_score"], b["state"]),
                         ("SCOREBOARD", 2, 1, "PLAYING"))

    def test_mirror_match_gives_away_side_another_colour(self):
        start = json.loads(json.dumps(GAME_START))
        start["teams"][1]["captain"] = {"id": 3, "name": "Mario"}
        self.assertEqual(sl.team_colors(start), ("0x00ffff", sl.CLASH_COLOR))

    def test_unreachable_hexy_does_not_raise(self):
        bridge = sl.Bridge(sl.Hexy("127.0.0.1:1", timeout=0.2), timer=ManualTimer, sleep=lambda s: None)
        bridge.handle(GAME_START)
        bridge.handle(goal(2, 0, [1, 0]))
        bridge.handle(game_end(3, 0, [1, 0]))


class StreamTest(unittest.TestCase):
    """follow_game against a real socket, as the game would serve it."""

    def test_reads_lines_and_restores_when_the_game_goes_away(self):
        hexy = FakeHexy()
        self.addCleanup(hexy.server.server_close); self.addCleanup(hexy.server.shutdown)
        bridge = sl.Bridge(sl.Hexy(hexy.url), linger=0, sleep=lambda s: None)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        stop = threading.Event()

        def game():
            conn, _ = listener.accept()
            for event in ({"event": "hello", "version": 1}, GAME_START, goal(2, 0, [1, 0]),
                          game_end(3, 0, [1, 0])):
                conn.sendall((json.dumps(event) + "\n").encode())
            conn.close()
            listener.close()

        threading.Thread(target=game, daemon=True).start()
        thread = threading.Thread(target=sl.follow_game, args=("127.0.0.1", port, bridge, 0.2, stop), daemon=True)
        thread.start()
        for _ in range(100):
            if hexy.mode == "CLOCK" and hexy.gets("/scoreboard/p1/inc"):
                break
            threading.Event().wait(0.05)
        stop.set()
        thread.join(2)
        self.assertEqual(hexy.gets("/scoreboard/p1/inc"), ["/scoreboard/p1/inc"])
        self.assertEqual(hexy.mode, "CLOCK")


if __name__ == "__main__":
    unittest.main()
