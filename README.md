# WS2812B strip on Raspberry Pi 5

## Working wiring

| Strip wire | Connection |
| ---------- | ---------- |
| 5V         | External 5V 15A power supply (+5V) — **not** connected to the Pi's 5V rail |
| GND        | External 5V 15A power supply (GND) **and** Raspberry Pi 5 GND (physical pin 6) |
| DIN        | 330 ohm resistor -> Raspberry Pi 5 GPIO17 (physical pin 11) |

WS2812B data is directional: connect to the **DIN/input** end of the strip. The Pi's GND must remain tied to the external supply's GND so the data signal has a common reference.

> **GPIO4 note:** GPIO4 (physical pin 7) on this Pi is damaged or shorted low. The strip was moved to GPIO17. Use GPIO17 unless GPIO4 is repaired.

## Power budget & window layout

The strip is powered from an external **5V 15A** power supply (75W). All **277 LEDs** can be lit at once; because 277 WS2812B pixels at full bright white can draw up to ~16.6A, `WS2812BStrip` automatically enforces a **12A continuous software current cap** (`MAX_CURRENT_MA = 12000`), smoothly scaling brightness down only when a frame would exceed 12A. This strip has **277 LEDs** (trimmed by 23 LEDs from 300); adjust with `--num-leds` if needed.

The strip is installed around the outside of a rectangular window, starting halfway up the left side and going clockwise (defined in `window_geometry.py`):

- **Left (upper half):** indices `0..39` (40 LEDs, mid-left -> top-left)
- **Top:** indices `40..98` (59 LEDs, top-left -> top-right)
- **Right:** indices `99..177` (79 LEDs, top-right -> bottom-right)
- **Bottom:** indices `178..236` (59 LEDs, bottom-right -> bottom-left)
- **Left (lower half):** indices `237..276` (40 LEDs, bottom-left -> mid-left)

## Run

Python:

```bash
cd /home/rzirkel/simon_led_strip
python3 first_led_red.py
```

C (precompiled as `./first_led_red`):

```bash
cd /home/rzirkel/simon_led_strip
./first_led_red
```

Use a different pin with either program:

```bash
python3 first_led_red.py --pin 4
./first_led_red 4
```

## Chase animation

`chase.py` moves a lit pixel from the first LED to the last. Only one LED is lit by default. With `--step N`, it advances N LEDs per frame and lights all N adjacent LEDs, so every LED is covered.

```bash
cd /home/rzirkel/simon_led_strip
python3 chase.py                 # red, smooth one-pixel sweep (~18.8 s)
python3 chase.py --delay 0       # fastest smooth one-pixel sweep (~3.0 s)
python3 chase.py --delay 0 --step 2   # 2-LED block, every LED lit (~1.5 s)
python3 chase.py --delay 0 --step 10  # 10-LED block, every LED lit (~0.3 s)
python3 chase.py --color orange  # any CSS/X11 color name
python3 chase.py --color '#ff8800'    # hex color
python3 chase.py --color rainbow # full color cycle along the strip
python3 chase.py --pingpong      # bounce back and forth until Ctrl+C
python3 chase.py --pingpong --rounds 3 --step 10 --delay 0   # 3 round trips
python3 chase.py --num-leds 277  # explicit count (default is 277)
python3 chase.py --pin 4         # use a different GPIO
```

Colors can be any CSS/X11 name (`orange`, `rebeccapurple`, `light slate gray`) or a hex value (`#ff8800`, `ff8800`, or `#f80`), as well as `rainbow`.

`--step` accepts `1` through `--num-leds`. At `--step 10`, the moving block is 10 LEDs long and every LED still lights.

Every frame sends the whole strip, so each frame takes the same time and every pixel is refreshed. That keeps the sweep speed constant and avoids stale or partially-updated pixels, which caused choppy motion and wrong colors when only part of the strip was transmitted. At `--delay 0`, a smooth single-pixel sweep takes about 3.0 s; each frame needs about 9.5 ms at the WS2812B data rate. Use `--step` for a faster sweep that still lights every LED.

A one-way sweep leaves the final block lit. With `--pingpong`, the animation bounces between the two ends until Ctrl+C; add `--rounds N` to stop after N round trips. Ctrl+C clears the strip.

## Interactive LED Playground

`led_playground.py` is an interactive keyboard-controlled playground with **52 full-strip patterns** (26 lowercase `a`-`z` + 26 uppercase `A`-`Z` with `Shift` or `Caps Lock`), 10 solid colors, 12 color palettes on the function keys, turbo speeds, brightness controls, pause/resume, and manual arrow control.

```bash
cd /home/rzirkel/simon_led_strip
python3 led_playground.py
```

### Controls

| Key | Action |
| --- | ------ |
| `a`-`z` | Choose a lowercase full-strip pattern (e.g. `c` = Caterpillar, `f` = Fireflies, `m` = Meteor, `p` = Prism, `w` = Wave, `z` = Zipper) |
| `A`-`Z` (`Shift` / `Caps Lock`) | Choose an uppercase full-strip pattern (e.g. `A` = Aurora, `C` = Campfire, `F` = Fireworks, `H` = Hyperspace, `L` = Lava, `M` = Matrix, `V` = Volcano, `Z` = Zapper) |
| `Enter` | Cycle to the next pattern |
| `1`-`9`, `0` | Choose a single LED color (`1` red, `2` orange, `3` yellow, `4` green, `5` cyan, `6` blue, `7` purple, `8` magenta, `9` pink, `0` white) |
| `Up` / `Down` | Cycle forward / backward through the single colors |
| `F1`-`F12` | Choose a color palette (`F1` Rainbow, `F2` Cool, `F3` Warm, `F4` Pastel, `F5` Ocean, `F6` Forest, `F7` Sunset, `F8` Neon, `F9` Candy, `F10` Fire, `F11` Ice, `F12` Galaxy) |
| `+` / `-` | Faster / slower (speeds `1`-`10` reduce frame delay to zero; speeds `11`-`14` engage turbo stepping) |
| `PgUp` / `PgDn` | Brighter / dimmer (`10%`-`100%`, default `70%`) |
| `Space` | Pause the current pattern; press `Space` again to resume |
| `Ctrl` (Left or Right) | Turn OFF all LEDs and pause the pattern; press `Ctrl` again to turn LEDs back on and resume |
| `Left` / `Right` | Stop the pattern and shift all lit LEDs left or right |
| `Ctrl+C` | Quit and clear the strip |

### Automatic Startup

`led_playground.py` is configured to run automatically on boot as a systemd user service (`~/.config/systemd/user/led-playground.service`). It listens directly to `/dev/input/event*` keyboard devices (and auto-detects newly plugged-in USB/Bluetooth keyboards), so all keys—including standalone Left/Right `Ctrl`—work immediately upon boot without needing an open terminal window.

Useful service commands:

```bash
systemctl --user status led-playground.service    # check status / logs
systemctl --user restart led-playground.service   # restart the service
systemctl --user stop led-playground.service      # stop before running chase.py or manual scripts
systemctl --user start led-playground.service     # start again
```

### Pattern Map

Lowercase (`a`-`z`):
- `a` Arcade, `b` Bouncer, `c` Caterpillar, `d` Dash, `e` Echo, `f` Fireflies
- `g` Gallop, `h` Heartbeat, `i` Inchworm, `j` Juggle, `k` Kaleidoscope, `l` Lighthouse
- `m` Meteor, `n` Nova, `o` Orbit, `p` Prism, `q` Quantum, `r` Runner
- `s` Sparkle, `t` Twinkle, `u` UFO, `v` Vortex, `w` Wave, `x` X-Ray, `y` Yo-Yo, `z` Zipper

Uppercase (`Shift` + `A`-`Z` or `Caps Lock`):
- `A` Aurora, `B` Blizzard, `C` Campfire, `D` Dominoes, `E` EQ, `F` Fireworks
- `G` Glitch, `H` Hyperspace, `I` Icicles, `J` Jellyfish, `K` Knight, `L` Lava
- `M` Matrix, `N` Nebula, `O` Ocean, `P` Pinball, `Q` Quake, `R` Ripple
- `S` Strobe, `T` Tornado, `U` Underwater, `V` Volcano, `W` Warp, `X` Xenon, `Y` Yin-Yang, `Z` Zapper

## Troubleshooting

- **Wrong colors or skipped LEDs:** check the DIN connection and the 330 ohm resistor first, and make sure DIN is the input end of the strip. The Pi's 3.3V data output is below the WS2812B 5V logic specification; if colors are inconsistent or updates are intermittent, add a 74AHCT125 (or similar) level shifter between GPIO17 and DIN.
- **Only part of the strip updates:** make sure `--num-leds` matches the actual pixel count (277 here).
- The startup line prints the RGB value being used, for example `blue ... RGB 0,0,255`, so you can confirm what the program is sending.

## Files

- `first_led_red.py` - Python/RP1 PIO version (default GPIO17)
- `first_led_red.c` - C version using Raspberry Pi's `libpio` (default GPIO17)
- `first_led_red` - compiled C binary
- `chase.py` - one-LED chase with arbitrary colors, block steps, and pingpong
- `led_playground.py` - interactive keyboard LED playground (26 A-Z patterns, F1-F12 color palettes, turbo `--step` speeds, pause, and arrow-key manual control)
