# strikers-lights

Puts [Strikers](https://github.com/pbrogan12/strikers) matches on a [Hexy](https://github.com/pbrogan12/hex128) clock.

| In the game | On the Hexy |
| --- | --- |
| Match starts | Switches to the scoreboard at 0–0, home on the left, in the captains' colours |
| Goal | The scorer's score goes up and their half of the board blinks |
| Super Strike | The score goes up by every point it was worth and the whole board strobes white and the scorer's colour |
| Perfect pass | The passing side's half flashes white |
| Match ends | Final score with the winner's side pulsing; after 30 s the Hexy goes back to what it was showing before, with its own scoreboard colours |

## Setup

Works with the Hexy's stock firmware: it only uses the scoreboard API that's already there (`create_game`, `p1/inc`, `p2/dec` and so on, plus colours).

1. **Game**: turn on the event stream in `strikers.ini`:

   ```ini
   [events]
   events_port = 41220
   ```

2. **Bridge**: Python 3.9+, standard library only. Run it on the machine playing the game:

   ```sh
   python3 strikers_lights.py --hexy hexy-XXXXXX.local
   ```

   Start it before or after the game; it waits for the game and reconnects whenever the game restarts.

## Options

| Flag | Default | |
| --- | --- | --- |
| `--hexy` | `$HEXY_URL` or `$HEXY_IP` | The Hexy's hostname or IP |
| `--game-host` | `127.0.0.1` | `events_host` from `strikers.ini` |
| `--game-port` | `41220` | `events_port` from `strikers.ini` |
| `--linger` | `30` | Seconds to show the result before restoring the Hexy; negative keeps the scoreboard up |
| `--no-team-colors` | | Keep the scoreboard's own colours |
| `--no-flash` | | Only keep the score; no blinking on goals and passes |
| `-v` | | Log every Hexy request |

## Notes

- On each goal the bridge reads the Hexy's score and calls inc or dec until it matches the game's, so a missed event or a goal that online rollback later undoes is put right by the next update.
- The flashes work by changing the scoreboard's colours several times a second over HTTP, so expect them to be a little less crisp than a firmware animation. The Hexy saves colours to flash memory on every change; a few dozen writes per goal is well within what the ESP32's wear-levelled storage handles, but use `--no-flash` if you'd rather avoid it.
- The winner pulses because the bridge sets the scoreboard's "play till" to the winner's score when the match ends. A draw, or a forfeit by the side that was ahead, shows no winner.
- While a match is on, the scoreboard's colours and play-till belong to the bridge. It puts your own back when it restores the Hexy (or when you stop it with Ctrl-C).
- In online play, events from a moment the rollback undoes may still arrive (see `strikers.ini`), so a perfect pass can occasionally flash for a pass that didn't count.

## Tests

```sh
python3 -m unittest discover -s tests
```
