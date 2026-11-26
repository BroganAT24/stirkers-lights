"""A Hexy clock's scoreboard, through the stock firmware's HTTP API."""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

from common import Output, Teams, base_url, http_json, log, valid_score

WHITE = "0x0000ff"
BLACK = "0x000000"
# High enough that the Hexy never calls a winner mid-match; Strikers decides that.
PLAY_TILL_DURING_MATCH = 99
# Most inc/dec calls made to catch the score up in one go.
MAX_SCORE_STEPS = 30


class Hexy:
    def __init__(self, address: str, timeout: float = 2.0):
        self.base_url = base_url(address)
        self.timeout = timeout

    def call(self, method: str, path: str, **params: Any) -> Optional[dict]:
        reply = http_json(self.base_url + path, method, params, timeout=self.timeout, label="Hexy")
        return reply if isinstance(reply, dict) or reply is None else {}


class HexyOutput(Output):
    """Scoreboard at 0-0 in the captains' colours, inc/dec to keep score, colour blinks for
    goals and passes, and the winner pulsing at full time."""

    name = "Hexy"

    def __init__(self, hexy: Hexy, use_team_colors: bool = True, flashes: bool = True,
                 sleep: Callable[[float], None] = time.sleep):
        self.hexy = hexy
        self.use_team_colors = use_team_colors
        self.flashes = flashes
        self._sleep = sleep
        self._saved: Optional[dict] = None
        self._colors: list[str] = ["0x00ffff", "0xa0ffff"]

    def take_over(self) -> None:
        if self._saved is not None:
            return
        settings = self.hexy.call("GET", "/settings") or {}
        board = self.hexy.call("GET", "/scoreboard") or {}
        self._saved = {
            "mode": settings.get("mode", "CLOCK"),
            "scoreboard": {
                k: board[k] for k in ("p1_color", "p2_color", "play_till", "win_by_two") if k in board
            },
        }
        self._colors = [board.get("p1_color", self._colors[0]), board.get("p2_color", self._colors[1])]
        self._new_game()
        self.hexy.call("POST", "/settings", mode="SCOREBOARD")

    def start_match(self, teams: Optional[Teams]) -> None:
        if teams and self.use_team_colors:
            self._set_colors(teams[0].hexy, teams[1].hexy)
        self._new_game()

    def score(self, score: list[int]) -> None:
        self._sync_score(score)

    def goal(self, side: int, score: list[int], super_strike: bool) -> None:
        self._sync_score(score)
        if not self.flashes:
            return
        if super_strike:
            self._flash_board(self._colors[side])
        else:
            self._flash_half(side)

    def perfect_pass(self, side: int) -> None:
        if self.flashes:
            self._flash_half(side, flash=WHITE, times=1, on=0.25)

    def end_match(self, winner: int, score: Optional[list[int]]) -> None:
        board = self._sync_score(score)
        self._show_winner(winner, board)

    def restore(self) -> None:
        saved, self._saved = self._saved, None
        if saved is None:
            return
        if saved["scoreboard"]:
            self.hexy.call("POST", "/scoreboard", **saved["scoreboard"])
        if saved["mode"] != "SCOREBOARD":
            self.hexy.call("POST", "/settings", mode=saved["mode"])
        log.info("Hexy back to %s", saved["mode"])

    # Scoreboard

    def _new_game(self) -> None:
        self.hexy.call("POST", "/scoreboard/create_game",
                       play_till=PLAY_TILL_DURING_MATCH, win_by_two=False)

    def _sync_score(self, target: Any) -> Optional[dict]:
        """Inc or dec each side until the Hexy shows the game's score; returns its state."""
        board = self.hexy.call("GET", "/scoreboard")
        if board is None or not valid_score(target):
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
        mine = board.get(("p1_score", "p2_score")[winner])
        theirs = board.get(("p2_score", "p1_score")[winner])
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
