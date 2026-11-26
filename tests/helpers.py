"""Fakes shared by the tests: the game's events, a Hexy, a WLED and a hand-fired timer."""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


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


class FakeWled:
    """Records /json/state posts and keeps segments the way WLED does (stop 0 deletes)."""

    EFFECTS = ["Solid", "Blink", "Breathe", "Strobe", "Chase Flash", "Fireworks Starburst"]

    def __init__(self, count=60):
        self.posts = []
        self.count = count
        self.state = {"on": False, "bri": 90, "mainseg": 0,
                      "seg": [{"id": 0, "start": 0, "stop": count, "fx": 2, "col": [[0, 0, 255]]},
                              {"id": 3, "start": 10, "stop": 20, "fx": 1, "col": [[255, 255, 0]]}]}
        wled = self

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
                if path == "/json/state":
                    return self._reply(json.loads(json.dumps(wled.state)))
                if path == "/json/info":
                    return self._reply({"ver": "0.15.0", "leds": {"count": wled.count}})
                if path == "/json/eff":
                    return self._reply(wled.EFFECTS)
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                wled.posts.append(body)
                wled.apply(body)
                self._reply({"success": True})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def apply(self, body):
        for k in ("on", "bri", "mainseg"):
            if k in body:
                self.state[k] = body[k]
        segs = {s["id"]: s for s in self.state["seg"]}
        for change in body.get("seg", []):
            i = change["id"]
            if change.get("stop") == 0:
                segs.pop(i, None)
            else:
                segs.setdefault(i, {"id": i}).update(change)
        self.state["seg"] = sorted(segs.values(), key=lambda s: s["id"])

    def seg(self, i):
        return next(s for s in self.state["seg"] if s["id"] == i)

    def effect(self, i):
        return self.EFFECTS[self.seg(i)["fx"]]
