# strikers-lights

Puts [Strikers](https://github.com/pbrogan12/strikers) matches on a [Hexy](https://github.com/pbrogan12/hex128) clock and [WLED](https://kno.wled.ge) lights.

| In the game | Hexy | WLED |
| --- | --- | --- |
| Match starts | Scoreboard at 0–0, home on the left, in the captains' colours | Strip split in half in the captains' colours, home first |
| Perfect pass | The passing side's half flashes white | A green pulse |
| Goal | The scorer's score goes up and their half blinks | 5 s light show (Chase Flash) in the scorer's colour, then back to the halves |
| Super Strike | Score goes up by every point it was worth; the whole board strobes | A flash of white, then the goal light show |
| Match ends | Final score, the winner's side pulsing | Light show (Fireworks Starburst) in the winner's colour |
| 30 s later | Back to what it was showing before, with your own scoreboard settings | Back to exactly how it was: on/off, brightness, segments and effects |

Captain colours: Mario red, Luigi green, Peach pink, Daisy orange, Yoshi lime, Wario yellow, Waluigi purple, Donkey Kong brown, Super Team gold. In a mirror match the away side is cyan.

## Setup

Works with stock firmware on both: the Hexy's existing scoreboard API (`create_game`, `p1/inc`, `p2/dec` and so on, plus colours) and WLED's JSON API.

1. **Game**: turn on the event stream in `strikers.ini`:

   ```ini
   [events]
   events_port = 41220
   ```

2. **Bridge**: Python 3.9+, standard library only. Run it on the machine playing the game, with whichever lights you have:

   ```sh
   python3 strikers_lights.py --hexy hexy-XXXXXX.local --wled 192.168.1.60
   ```

   Either one on its own works too, and `--wled` can be given more than once. Start it before or after the game; it waits for the game and reconnects whenever the game restarts.

## Options

| Flag | Default | |
| --- | --- | --- |
| `--hexy` | `$HEXY_URL` or `$HEXY_IP` | The Hexy's hostname or IP |
| `--wled` | `$WLED_URL` | A WLED device's hostname or IP; repeat for several |
| `--game-host` | `127.0.0.1` | `events_host` from `strikers.ini` |
| `--game-port` | `41220` | `events_port` from `strikers.ini` |
| `--linger` | `30` | Seconds to show the result before restoring the lights; negative keeps it up |
| `--no-team-colors` | | Hexy keeps its own scoreboard colours |
| `--no-flash` | | Hexy only keeps the score; no blinking on goals and passes |
| `-v` | | Log every request |

## Notes

- Each set of lights runs on its own thread, so the Hexy's blinking never holds up a WLED show.
- **Hexy**: on each goal the bridge reads the Hexy's score and calls inc or dec until it matches the game's, so a missed event or a goal that online rollback later undoes is put right by the next update.
- **Hexy**: the flashes are colour changes over HTTP, a little less crisp than a firmware animation. The Hexy saves colours to flash memory on every change; a few dozen writes per goal is well within what the ESP32's wear-levelled storage handles, but `--no-flash` avoids it.
- **Hexy**: the winner pulses because the bridge sets the scoreboard's "play till" to the winner's score. A draw, or a forfeit by the side that was ahead, shows no winner.
- **WLED**: during a match the strip is two segments (0 and 1, the away half mirrored); any other segments are removed and come back afterwards. It keeps your brightness, apart from the Super Strike flash at full.
- **WLED**: effects are looked up by name on the device, since their numbers change between WLED versions. To use others, edit `GOAL_EFFECTS` and `WIN_EFFECTS` in `wled.py`; timings are there too.
- A new moment cuts off the one still running: a goal straight after a perfect pass starts its show at once.
- The bridge puts every light back when it restores (or when you stop it with Ctrl-C). If it crashes mid-match they stay as the match left them.
- In online play, events from a moment the rollback undoes may still arrive (see `strikers.ini`), so a perfect pass can occasionally pulse for a pass that didn't count.

## Layout

| File | |
| --- | --- |
| `strikers_lights.py` | Reads the game, decides what happened, runs the lights; the command line |
| `hexy.py` | The Hexy scoreboard |
| `wled.py` | WLED |
| `common.py` | Captain colours and what every set of lights implements (`Output`) |

## Tests

```sh
python3 -m unittest discover -s tests
```
