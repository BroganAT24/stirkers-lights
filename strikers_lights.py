#!/usr/bin/env python3
"""Lights up a Hexy clock from Strikers' match event stream.

Strikers sends one JSON object per line over TCP (events_port in strikers.ini).
This reads them and drives the Hexy's scoreboard through its existing HTTP API,
with no firmware changes:

  game_start    switch the Hexy to SCOREBOARD at 0-0, in the captains' colours
  goal          bring the score up to date with the scoreboard's inc/dec calls and
                strobe the scorer's half (the whole board for a Super Strike)
  perfect_pass  flash the passing side's half white
  game_end      show the final score with the winner pulsing, then put the Hexy back
                to whatever it was doing before the match

Standard library only: python3 strikers_lights.py --hexy hexy-XXXXXX.local
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

log = logging.getLogger("strikers-lights")

EVENTS_VERSION = 1
DEFAULT_GAME_PORT = 41220

# Hexy colours are HSV packed as 0xHHSSVV, with FastLED's 0-255 hue wheel.
TEAM_COLORS = {
    "Mario": "0x00ffff",        # red
    "Luigi": "0x60ffff",        # green
    "Peach": "0xe0a0ff",        # pink
    "Daisy": "0x1cffff",        # orange
    "Yoshi": "0x50ffff",        # lime
    "Wario": "0x40ffff",        # yellow
    "Waluigi": "0xc0ffff",      # purple
    "Donkey Kong": "0x10ffa0",  # brown
    "Super Team": "0x2c90ff",   # gold
}
CLASH_COLOR = "0x80ffff"  # cyan, for the away side when both captains share a colour
WHITE = "0x0000ff"
BLACK = "0x000000"

# High enough that the Hexy never calls a winner mid-match; Strikers decides that.
PLAY_TILL_DURING_MATCH = 99
# Most inc/dec calls made to catch the score up in one go.
MAX_SCORE_STEPS = 30


def team_colors(game_start: dict) -> Optional[tuple[str, str]]:
    """The home and away colours for a match, or None if a captain is unknown."""
    try:
        home, away = (TEAM_COLORS.get(t["captain"]["name"]) for t in game_start["teams"][:2])
    except (KeyError, TypeError, ValueError):
        return None
    if home is None or away is None:
        return None
    if home == away:
        away = CLASH_COLOR
    return home, away


class Hexy:
    """The Hexy's HTTP API. Failures are logged, not raised: the game keeps going."""

    def __init__(self, base_url: str, timeout: float = 2.0):
        if "://" not in base_url:
            base_url = "http://" + base_url
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def call(self, method: str, path: str, **params: Any) -> Optional[dict]:
        query = urllib.parse.urlencode(
            {k: str(v).lower() if isinstance(v, bool) else v for k, v in params.items()}
        )
        url = f"{self.base_url}{path}" + (f"?{query}" if query else "")
        req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read()
        except (urllib.error.URLError, OSError) as e:
            log.warning("Hexy %s %s failed: %s", method, path, e)
            return None
        log.debug("Hexy %s %s", method, url)
        try:
            return json.loads(body) if body else {}
        except ValueError:
            return {}


class Bridge:
    """Turns match events into Hexy calls."""

    def __init__(
        self,
        hexy: Hexy,
        linger: float = 30.0,
        use_team_colors: bool = True,
        flashes: bool = True,
        timer: Callable[[float, Callable[[], None]], Any] = threading.Timer,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.hexy = hexy
        self.linger = linger  # seconds to show the result; negative keeps it up
        self.use_team_colors = use_team_colors
        self.flashes = flashes
        self._timer_factory = timer
        self._sleep = sleep
        self._lock = threading.RLock()
        self._saved: Optional[dict] = None  # the Hexy as it was before the match
        self._colors: list[str] = []  # p1 and p2 colours for this match
        self._restore_timer: Any = None
        self._last_seq = 0

    @property
    def active(self) -> bool:
        return self._saved is not None

    def handle(self, event: dict) -> None:
        kind = event.get("event")
        with self._lock:
            seq = event.get("seq")
            if isinstance(seq, int):
                if self._last_seq and seq > self._last_seq + 1:
                    log.warning("missed %d event(s)", seq - self._last_seq - 1)
                self._last_seq = seq
            handler = getattr(self, f"_on_{kind}", None)
            if handler is None:
                log.debug("ignoring %s", kind)
                return
            handler(event)

    def disconnected(self) -> None:
        """The game went away; treat it like a match that ended."""
        with self._lock:
            self._last_seq = 0
            if self.active and self._restore_timer is None:
                self._schedule_restore()

    def shutdown(self) -> None:
        with self._lock:
            self._restore()

    # Events

    def _on_hello(self, event: dict) -> None:
        version = event.get("version")
        if version != EVENTS_VERSION:
            log.warning("game speaks events version %s; this knows %s", version, EVENTS_VERSION)
        self._last_seq = 0
        log.info("connected to the game")

    def _on_game_start(self, event: dict) -> None:
        self._take_over()
        colors = team_colors(event) if self.use_team_colors else None
        if colors:
            self._set_colors(*colors)
        self._new_game()
        names = [t.get("captain", {}).get("name", "?") for t in event.get("teams", [])]
        log.info("match started: %s", " vs ".join(names))

    def _on_goal(self, event: dict) -> None:
        self._take_over()
        self._sync_score(event.get("score"))
        side = event.get("side")
        super_strike = bool(event.get("super_strike"))
        log.info("%s for side %s, %s", "SUPER STRIKE" if super_strike else "goal", side,
                 event.get("score"))
        if side not in (0, 1) or not self.flashes:
            return
        if super_strike:
            self._flash_board(self._colors[side])
        else:
            self._flash_half(side)

    def _on_perfect_pass(self, event: dict) -> None:
        side = event.get("side")
        if side not in (0, 1):
            return
        self._take_over()
        log.info("perfect pass for side %s", side)
        if self.flashes:
            self._flash_half(side, flash=WHITE, times=1, on=0.25)

    def _on_overtime(self, event: dict) -> None:
        self._take_over()
        self._sync_score(event.get("score"))
        log.info("overtime")

    def _on_game_end(self, event: dict) -> None:
        if not self.active:
            return
        winner = event.get("winner", -1)
        score = event.get("score")
        board = self._sync_score(score)
        log.info("match over (%s): winner side %s, %s", event.get("reason"), winner, score)
        if event.get("reason") == "quit":
            self._restore()
            return
        self._show_winner(winner, board)
        self._schedule_restore()

    # Scoreboard

    def _new_game(self) -> None:
        self.hexy.call("POST", "/scoreboard/create_game",
                       play_till=PLAY_TILL_DURING_MATCH, win_by_two=False)

    def _sync_score(self, target: Any) -> Optional[dict]:
        """Inc or dec each side until the Hexy shows the game's score; returns its state."""
        board = self.hexy.call("GET", "/scoreboard")
        if board is None or not _valid_score(target):
            return board
        for i, player in enumerate(("p1", "p2")):
            key = f"{player}_score"
            for _ in range(MAX_SCORE_STEPS):
                current = board.get(key)
                if not isinstance(current, int) or current == target[i]:
                    break
                step = "inc" if target[i] > current else "dec"
                result = self.hexy.call("GET", f"/scoreboard/{player}/{step}")
                if result is None:
                    return board
                if key not in result:  # unexpected reply: don't loop blind
                    break
                board = result
        return board

    def _show_winner(self, winner: int, board: Optional[dict]) -> None:
        """Pulse the winner: the Hexy does that once a side reaches play_till, so set
        play_till to the winner's score. A tie or a forfeit loss on the pitch shows none."""
        if winner not in (0, 1) or not board:
            return
        mine, theirs = board.get(("p1_score", "p2_score")[winner]), board.get(("p2_score", "p1_score")[winner])
        if isinstance(mine, int) and isinstance(theirs, int) and mine > theirs:
            self.hexy.call("POST", "/scoreboard", play_till=mine, win_by_two=False)

    def _set_colors(self, p1: str, p2: str) -> None:
        self._colors = [p1, p2]
        self.hexy.call("POST", "/scoreboard", p1_color=p1, p2_color=p2)

    def _flash_half(self, side: int, flash: str = BLACK, times: int = 4,
                    on: float = 0.15, off: float = 0.15) -> None:
        """Blink one side's colour; it always ends back on the team colour."""
        param = ("p1_color", "p2_color")[side]
        color = self._colors[side]
        for _ in range(times):
            self.hexy.call("POST", "/scoreboard", **{param: flash})
            self._sleep(on)
            self.hexy.call("POST", "/scoreboard", **{param: color})
            self._sleep(off)

    def _flash_board(self, color: str, times: int = 8, step: float = 0.1) -> None:
        """Strobe the whole board white and the scorer's colour, then back to normal."""
        for _ in range(times):
            self.hexy.call("POST", "/scoreboard", p1_color=WHITE, p2_color=WHITE)
            self._sleep(step)
            self.hexy.call("POST", "/scoreboard", p1_color=color, p2_color=color)
            self._sleep(step)
        self.hexy.call("POST", "/scoreboard", p1_color=self._colors[0], p2_color=self._colors[1])

    # Taking over the Hexy and giving it back

    def _take_over(self) -> None:
        """Remember what the Hexy was showing, then switch it to a fresh scoreboard."""
        self._cancel_restore()
        if self.active:
            return
        settings = self.hexy.call("GET", "/settings") or {}
        board = self.hexy.call("GET", "/scoreboard") or {}
        self._saved = {
            "mode": settings.get("mode", "CLOCK"),
            "scoreboard": {
                k: board[k] for k in ("p1_color", "p2_color", "play_till", "win_by_two") if k in board
            },
        }
        self._colors = [board.get("p1_color", "0x00ffff"), board.get("p2_color", "0xa0ffff")]
        self._new_game()
        self.hexy.call("POST", "/settings", mode="SCOREBOARD")

    def _schedule_restore(self) -> None:
        self._cancel_restore()
        if self.linger < 0:
            return
        timer = self._timer_factory(self.linger, self._restore_from_timer)
        if hasattr(timer, "daemon"):
            timer.daemon = True
        self._restore_timer = timer
        timer.start()

    def _restore_from_timer(self) -> None:
        with self._lock:
            if self._restore_timer is not None:
                self._restore()

    def _cancel_restore(self) -> None:
        if self._restore_timer is not None:
            self._restore_timer.cancel()
            self._restore_timer = None

    def _restore(self) -> None:
        self._cancel_restore()
        saved, self._saved = self._saved, None
        if saved is None:
            return
        if saved["scoreboard"]:
            self.hexy.call("POST", "/scoreboard", **saved["scoreboard"])
        if saved["mode"] != "SCOREBOARD":
            self.hexy.call("POST", "/settings", mode=saved["mode"])
        log.info("Hexy back to %s", saved["mode"])


def _valid_score(score: Any) -> bool:
    return (isinstance(score, list) and len(score) == 2
            and all(isinstance(s, int) and s >= 0 for s in score))


def follow_game(host: str, port: int, bridge: Bridge, retry: float = 3.0,
                stop: Optional[threading.Event] = None) -> None:
    """Read events from the game until stopped, reconnecting whenever it goes away."""
    stop = stop or threading.Event()
    waiting_logged = False
    while not stop.is_set():
        try:
            sock = socket.create_connection((host, port), timeout=retry)
        except OSError:
            if not waiting_logged:
                log.info("waiting for the game on %s:%d (events_port in strikers.ini)", host, port)
                waiting_logged = True
            stop.wait(retry)
            continue
        waiting_logged = False
        try:
            sock.settimeout(None)
            with sock, sock.makefile("r", encoding="utf-8") as lines:
                for line in lines:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        log.warning("unreadable line from the game: %.80s", line)
                        continue
                    if isinstance(event, dict):
                        bridge.handle(event)
                    if stop.is_set():
                        break
        except OSError as e:
            log.info("lost the game: %s", e)
        else:
            log.info("the game closed the connection")
        bridge.disconnected()
        stop.wait(retry)


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--hexy", default=os.environ.get("HEXY_URL") or os.environ.get("HEXY_IP"),
                        help="the Hexy's address, e.g. hexy-XXXXXX.local or 192.168.1.50 "
                             "(or set HEXY_URL / HEXY_IP)")
    parser.add_argument("--game-host", default="127.0.0.1", help="events_host from strikers.ini")
    parser.add_argument("--game-port", type=int, default=DEFAULT_GAME_PORT,
                        help=f"events_port from strikers.ini (default {DEFAULT_GAME_PORT})")
    parser.add_argument("--linger", type=float, default=30.0,
                        help="seconds to show the final score before restoring the Hexy's "
                             "previous mode; negative keeps the scoreboard up (default 30)")
    parser.add_argument("--no-team-colors", action="store_true",
                        help="keep the scoreboard's own colours instead of the captains'")
    parser.add_argument("--no-flash", action="store_true",
                        help="only keep the score; no flashing on goals and passes")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    if not args.hexy:
        parser.error("--hexy is required (or set HEXY_URL)")

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    hexy = Hexy(args.hexy)
    if hexy.call("GET", "/settings") is None:
        log.warning("can't reach the Hexy at %s yet; carrying on", hexy.base_url)
    bridge = Bridge(hexy, linger=args.linger, use_team_colors=not args.no_team_colors,
                    flashes=not args.no_flash)
    try:
        follow_game(args.game_host, args.game_port, bridge)
    except KeyboardInterrupt:
        bridge.shutdown()


if __name__ == "__main__":
    main()
