#!/usr/bin/env python3
"""Lights up a Hexy clock and WLED lights from Strikers' match event stream.

Strikers sends one JSON object per line over TCP (events_port in strikers.ini). This
reads them and drives whichever lights it was given:

  Hexy  scoreboard at 0-0 in the captains' colours, kept with inc/dec; blinks on goals
        and passes; the winner pulses at full time (stock firmware, see hexy.py)
  WLED  the strip split in half in the captains' colours; a green pulse for a perfect
        pass, a light show in the scorer's colour for a goal, a white flash first for a
        Super Strike, and a light show in the winner's colour at full time (see wled.py)

After the match (30 s by default) every light goes back to what it was doing before.

Standard library only:
  python3 strikers_lights.py --hexy hexy-XXXXXX.local --wled 192.168.1.60
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import socket
import threading
from typing import Any, Callable, Optional

from common import Output, log, match_teams, valid_score
from hexy import Hexy, HexyOutput
from wled import Wled, WledOutput

EVENTS_VERSION = 1
DEFAULT_GAME_PORT = 41220


class Worker:
    """Runs one output's calls in order on its own thread."""

    def __init__(self, output: Output):
        self.output = output
        self._queue: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name=output.name, daemon=True)
        self._thread.start()

    def call(self, method: str, *args: Any) -> None:
        self._queue.put((method, args))

    def close(self, timeout: float = 10.0) -> None:
        self._queue.put(None)
        self._thread.join(timeout)

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            method, args = item
            try:
                getattr(self.output, method)(*args)
            except Exception:  # one bad reply must not stop the lights for the night
                log.exception("%s %s failed", self.output.name, method)


class Bridge:
    """Turns match events into calls on every output."""

    def __init__(
        self,
        outputs: list[Output],
        linger: float = 30.0,
        timer: Callable[[float, Callable[[], None]], Any] = threading.Timer,
        threaded: bool = True,
    ):
        self.outputs = outputs
        self.linger = linger  # seconds to show the result; negative keeps it up
        self._timer_factory = timer
        self._workers = [Worker(o) for o in outputs] if threaded else []
        self._lock = threading.RLock()
        self._active = False
        self._restore_timer: Any = None
        self._last_seq = 0

    @property
    def active(self) -> bool:
        return self._active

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
            if self._active and self._restore_timer is None:
                self._schedule_restore()

    def shutdown(self) -> None:
        with self._lock:
            self._restore()
        for worker in self._workers:
            worker.close()

    # Events

    def _on_hello(self, event: dict) -> None:
        version = event.get("version")
        if version != EVENTS_VERSION:
            log.warning("game speaks events version %s; this knows %s", version, EVENTS_VERSION)
        self._last_seq = 0
        log.info("connected to the game")

    def _on_game_start(self, event: dict) -> None:
        self._take_over()
        self._emit("start_match", match_teams(event))
        names = [t.get("captain", {}).get("name", "?") for t in event.get("teams", [])]
        log.info("match started: %s", " vs ".join(names))

    def _on_goal(self, event: dict) -> None:
        side, score = event.get("side"), event.get("score")
        if side not in (0, 1) or not valid_score(score):
            return
        super_strike = bool(event.get("super_strike"))
        self._take_over()
        self._emit("goal", side, score, super_strike)
        log.info("%s for side %s, %s", "SUPER STRIKE" if super_strike else "goal", side, score)

    def _on_perfect_pass(self, event: dict) -> None:
        side = event.get("side")
        if side not in (0, 1):
            return
        self._take_over()
        self._emit("perfect_pass", side)
        log.info("perfect pass for side %s", side)

    def _on_overtime(self, event: dict) -> None:
        self._take_over()
        if valid_score(event.get("score")):
            self._emit("score", event["score"])
        log.info("overtime")

    def _on_game_end(self, event: dict) -> None:
        if not self._active:
            return
        winner = event.get("winner", -1)
        score = event.get("score") if valid_score(event.get("score")) else None
        log.info("match over (%s): winner side %s, %s", event.get("reason"), winner, score)
        if event.get("reason") == "quit":
            self._restore()
            return
        self._emit("end_match", winner if winner in (0, 1) else -1, score)
        self._schedule_restore()

    # Taking over the lights and giving them back

    def _emit(self, method: str, *args: Any) -> None:
        if self._workers:
            for worker in self._workers:
                worker.call(method, *args)
            return
        for output in self.outputs:
            try:
                getattr(output, method)(*args)
            except Exception:
                log.exception("%s %s failed", output.name, method)

    def _take_over(self) -> None:
        self._cancel_restore()
        if self._active:
            return
        self._active = True
        self._emit("take_over")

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
        if self._active:
            self._active = False
            self._emit("restore")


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
    import logging

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--hexy", default=os.environ.get("HEXY_URL") or os.environ.get("HEXY_IP"),
                        help="the Hexy's address, e.g. hexy-XXXXXX.local (or set HEXY_URL / HEXY_IP)")
    parser.add_argument("--wled", action="append", default=[],
                        help="a WLED device's address, e.g. wled-XXXXXX.local or 192.168.1.60; "
                             "repeat for several (or set WLED_URL)")
    parser.add_argument("--game-host", default="127.0.0.1", help="events_host from strikers.ini")
    parser.add_argument("--game-port", type=int, default=DEFAULT_GAME_PORT,
                        help=f"events_port from strikers.ini (default {DEFAULT_GAME_PORT})")
    parser.add_argument("--linger", type=float, default=30.0,
                        help="seconds to show the result before the lights go back to what they "
                             "were doing; negative keeps it up (default 30)")
    parser.add_argument("--no-team-colors", action="store_true",
                        help="Hexy keeps its own scoreboard colours instead of the captains'")
    parser.add_argument("--no-flash", action="store_true",
                        help="Hexy only keeps the score; no blinking on goals and passes")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    if not args.wled and os.environ.get("WLED_URL"):
        args.wled = [os.environ["WLED_URL"]]
    if not args.hexy and not args.wled:
        parser.error("give at least one of --hexy or --wled")

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(threadName)s %(message)s", datefmt="%H:%M:%S")
    outputs: list[Output] = []
    if args.hexy:
        hexy = Hexy(args.hexy)
        if hexy.call("GET", "/settings") is None:
            log.warning("can't reach the Hexy at %s yet; carrying on", hexy.base_url)
        outputs.append(HexyOutput(hexy, use_team_colors=not args.no_team_colors,
                                  flashes=not args.no_flash))
    for address in args.wled:
        wled = Wled(address)
        if wled.get("/json/info") is None:
            log.warning("can't reach WLED at %s yet; carrying on", wled.base_url)
        outputs.append(WledOutput(wled))

    bridge = Bridge(outputs, linger=args.linger)
    try:
        follow_game(args.game_host, args.game_port, bridge)
    except KeyboardInterrupt:
        bridge.shutdown()


if __name__ == "__main__":
    main()
