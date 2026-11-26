"""What the bridge and every kind of light share: teams, colours, HTTP and the Output interface."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Optional

log = logging.getLogger("strikers-lights")

RGB = tuple[int, int, int]


@dataclass(frozen=True)
class Team:
    name: str
    hexy: str  # Hexy colour: HSV packed as 0xHHSSVV, with FastLED's 0-255 hue wheel
    rgb: RGB   # for WLED


TEAMS = {
    t.name: t
    for t in (
        Team("Mario", "0x00ffff", (255, 0, 0)),             # red
        Team("Luigi", "0x60ffff", (0, 255, 0)),             # green
        Team("Peach", "0xe0a0ff", (255, 60, 150)),          # pink
        Team("Daisy", "0x1cffff", (255, 110, 0)),           # orange
        Team("Yoshi", "0x50ffff", (110, 255, 0)),           # lime
        Team("Wario", "0x40ffff", (255, 200, 0)),           # yellow
        Team("Waluigi", "0xc0ffff", (120, 0, 255)),         # purple
        Team("Donkey Kong", "0x10ffa0", (140, 60, 10)),     # brown
        Team("Super Team", "0x2c90ff", (255, 170, 40)),     # gold
    )
}
# For the away side when both captains share a colour.
CLASH = Team("Away", "0x80ffff", (0, 200, 255))  # cyan
# When the bridge joins a match already under way and never saw the captains.
DEFAULT_TEAMS = (Team("Home", "0x00ffff", (255, 0, 0)), Team("Away", "0xa0ffff", (0, 60, 255)))

Teams = tuple[Team, Team]


def match_teams(game_start: dict) -> Optional[Teams]:
    """The home and away teams of a game_start event, or None if a captain is unknown."""
    try:
        home, away = (TEAMS.get(t["captain"]["name"]) for t in game_start["teams"][:2])
    except (KeyError, TypeError, ValueError):
        return None
    if home is None or away is None:
        return None
    if home.rgb == away.rgb:
        away = CLASH
    return home, away


def valid_score(score: Any) -> bool:
    return (isinstance(score, list) and len(score) == 2
            and all(isinstance(s, int) and s >= 0 for s in score))


def base_url(address: str) -> str:
    if "://" not in address:
        address = "http://" + address
    return address.rstrip("/")


def http_json(url: str, method: str = "GET", params: Optional[dict] = None,
              body: Any = None, timeout: float = 2.0, label: str = "") -> Optional[Any]:
    """One request; the reply's JSON ({} if none), or None after logging a failure."""
    if params:
        query = urllib.parse.urlencode(
            {k: str(v).lower() if isinstance(v, bool) else v for k, v in params.items()})
        url = f"{url}?{query}"
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    elif method == "POST":
        data = b""
    req = urllib.request.Request(url, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            reply = resp.read()
    except (urllib.error.URLError, OSError) as e:
        log.warning("%s %s %s failed: %s", label, method, url, e)
        return None
    log.debug("%s %s %s %s", label, method, url, body if body is not None else "")
    try:
        return json.loads(reply) if reply else {}
    except ValueError:
        return {}


class Output:
    """A set of lights the bridge drives. Each runs on its own thread, so one being slow
    (or blinking) never holds up another. Every method may be called in any order."""

    name = "lights"

    def take_over(self) -> None:
        """Remember what the lights were showing; they belong to the match from now."""

    def start_match(self, teams: Optional[Teams]) -> None:
        """A new match at 0-0; teams is None if a captain is unknown."""

    def score(self, score: list[int]) -> None:
        """The score changed without a goal (overtime, or catching up)."""

    def goal(self, side: int, score: list[int], super_strike: bool) -> None:
        """side (0 home, 1 away) scored; score is home then away, after the goal."""

    def perfect_pass(self, side: int) -> None:
        pass

    def end_match(self, winner: int, score: Optional[list[int]]) -> None:
        """winner is 0, 1 or -1 for none. The lights stay on the result until restore()."""

    def restore(self) -> None:
        """Put back what take_over() remembered."""
