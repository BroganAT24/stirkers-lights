"""WLED lights, through WLED's JSON API (/json/state)."""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from common import DEFAULT_TEAMS, RGB, Output, Teams, base_url, http_json, log

GREEN: RGB = (0, 255, 0)
WHITE: RGB = (255, 255, 255)
BLACK: RGB = (0, 0, 0)

# Effects by name, best first: WLED's effect ids differ between versions, so they are
# looked up in the strip's own list (/json/eff). Solid if none of them is there.
GOAL_EFFECTS = ("Chase Flash", "Strobe Mega", "Strobe")
WIN_EFFECTS = ("Fireworks Starburst", "Fireworks", "Sparkle+", "Sparkle")

# Seconds each moment lasts before the lights go back to the two halves.
GOAL_SECONDS = 5.0
SUPER_STRIKE_FLASH_SECONDS = 0.4
PASS_PULSE_SECONDS = 0.5

# WLED transitions are in tenths of a second.
PASS_FADE_IN = 2
PASS_FADE_OUT = 8


class Wled:
    def __init__(self, address: str, timeout: float = 2.0):
        self.base_url = base_url(address)
        self.timeout = timeout

    def get(self, path: str) -> Optional[Any]:
        return http_json(self.base_url + path, timeout=self.timeout, label="WLED")

    def set_state(self, state: dict) -> Optional[Any]:
        return http_json(self.base_url + "/json/state", "POST", body=state,
                         timeout=self.timeout, label="WLED")


class WledOutput(Output):
    """The strip split in half in the captains' colours, home first; a green pulse for a
    perfect pass, a light show in the scorer's colour for a goal (after a white flash for
    a Super Strike), and a light show in the winner's colour at full time."""

    name = "WLED"

    def __init__(self, wled: Wled, goal_seconds: float = GOAL_SECONDS,
                 timer: Callable[[float, Callable[[], None]], Any] = threading.Timer):
        self.wled = wled
        self.goal_seconds = goal_seconds
        self._timer_factory = timer
        self._lock = threading.RLock()
        self._pending: Any = None  # the next step of a running moment
        self._saved: Optional[dict] = None
        self._count = 0
        self._effects: list[str] = []
        self._teams: Teams = DEFAULT_TEAMS

    # Output

    def take_over(self) -> None:
        with self._lock:
            if self._saved is not None:
                return
            state = self.wled.get("/json/state")
            info = self.wled.get("/json/info") or {}
            effects = self.wled.get("/json/eff")
            if not isinstance(state, dict):
                return  # unreachable: try again on the next event
            self._saved = state
            self._count = int(info.get("leds", {}).get("count", 0)) or _segments_end(state)
            self._effects = effects if isinstance(effects, list) else []
            self._teams = DEFAULT_TEAMS
            # Our two halves are segments 0 and 1; any others would cover them.
            extra = [{"id": s["id"], "stop": 0} for s in state.get("seg", [])
                     if isinstance(s, dict) and s.get("id", 0) >= 2]
            self._split(extra=extra)

    def start_match(self, teams: Optional[Teams]) -> None:
        with self._lock:
            if not self._ready():
                return
            self._teams = teams or DEFAULT_TEAMS
            self._split()

    def goal(self, side: int, score: list[int], super_strike: bool) -> None:
        with self._lock:
            if not self._ready():
                return
            color = self._teams[side].rgb
            if super_strike:
                self._show(WHITE, WHITE, "Solid", bri=255, tt=0)
                self._then(SUPER_STRIKE_FLASH_SECONDS, lambda: self._goal_show(color))
            else:
                self._goal_show(color)

    def perfect_pass(self, side: int) -> None:
        with self._lock:
            if not self._ready():
                return
            self._show(GREEN, GREEN, "Solid", tt=PASS_FADE_IN)
            self._then(PASS_PULSE_SECONDS, lambda: self._split(tt=PASS_FADE_OUT))

    def end_match(self, winner: int, score: Optional[list[int]]) -> None:
        with self._lock:
            if not self._ready():
                return
            if winner in (0, 1):
                color = self._teams[winner].rgb
                self._show(color, color, self._effect(WIN_EFFECTS), sx=128, ix=200)
            else:
                self._split()

    def restore(self) -> None:
        with self._lock:
            self._cancel()
            saved, self._saved = self._saved, None
            if saved is None:
                return
            saved_segs = [s for s in saved.get("seg", []) if isinstance(s, dict) and "id" in s]
            saved_ids = {s["id"] for s in saved_segs}
            state: dict[str, Any] = {
                "seg": saved_segs + [{"id": i, "stop": 0} for i in (0, 1) if i not in saved_ids],
            }
            for key in ("on", "bri", "mainseg"):
                if key in saved:
                    state[key] = saved[key]
            self.wled.set_state(state)
            log.info("WLED back to how it was")

    # Showing things

    def _ready(self) -> bool:
        if self._saved is None:
            self.take_over()
        if self._saved is None:
            return False
        self._cancel()
        return True

    def _goal_show(self, color: RGB) -> None:
        self._show(color, color, self._effect(GOAL_EFFECTS), bri=self._match_bri(), sx=200, ix=200)
        self._then(self.goal_seconds, self._split)

    def _split(self, tt: Optional[int] = None, extra: Optional[list] = None) -> None:
        home, away = self._teams
        self._show(home.rgb, away.rgb, "Solid", bri=self._match_bri(), tt=tt, extra=extra)

    def _show(self, home: RGB, away: RGB, effect: str, bri: Optional[int] = None,
              tt: Optional[int] = None, sx: int = 128, ix: int = 128,
              extra: Optional[list] = None) -> None:
        """Both halves: segment 0 is the home side, segment 1 (mirrored) the away side."""
        fx = self._effect_id(effect)
        half = max(self._count // 2, 1)

        def seg(i: int, start: int, stop: int, color: RGB) -> dict:
            return {"id": i, "start": start, "stop": stop, "on": True, "bri": 255,
                    "col": [list(color), list(BLACK), list(BLACK)], "fx": fx, "sx": sx, "ix": ix,
                    "pal": 0, "grp": 1, "spc": 0, "of": 0, "rev": i == 1, "mi": False, "frz": False}

        state: dict[str, Any] = {
            "on": True,
            "seg": [seg(0, 0, half, home), seg(1, half, max(self._count, half + 1), away)] + (extra or []),
        }
        if bri is not None:
            state["bri"] = bri
        if tt is not None:
            state["tt"] = tt
        self.wled.set_state(state)

    def _match_bri(self) -> int:
        bri = (self._saved or {}).get("bri")
        return bri if isinstance(bri, int) and bri > 0 else 128

    def _effect(self, names: tuple[str, ...]) -> str:
        for name in names:
            if name in self._effects:
                return name
        return "Solid"

    def _effect_id(self, name: str) -> int:
        try:
            return self._effects.index(name)
        except ValueError:
            return 0  # Solid

    # Timing: one pending step at a time; anything new replaces it.

    def _then(self, delay: float, step: Callable[[], None]) -> None:
        self._cancel()

        def run() -> None:
            with self._lock:
                if self._pending is timer and self._saved is not None:
                    self._pending = None
                    step()

        timer = self._timer_factory(delay, run)
        if hasattr(timer, "daemon"):
            timer.daemon = True
        self._pending = timer
        timer.start()

    def _cancel(self) -> None:
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None


def _segments_end(state: dict) -> int:
    stops = [s.get("stop", 0) for s in state.get("seg", []) if isinstance(s, dict)]
    return max([s for s in stops if isinstance(s, int)], default=0)
