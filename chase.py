#!/usr/bin/env python3
"""Move a lit pixel (or a 1-5 LED block with --step) along a WS2812B strip.

Safety: at most 5 LEDs are lit at any moment.
"""

import argparse
import colorsys
import re
import time

try:
    import webcolors
except ImportError:  # Fall back to the X11 color database below.
    webcolors = None

from first_led_red import GPIO_PIN, MAX_ACTIVE_LEDS, NUM_LEDS, WS2812BStrip

# Names added in CSS Color 4 that are not in CSS3 or older X11 databases.
EXTRA_COLORS = {
    "rebeccapurple": (102, 51, 153),
}

HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
X11_RGB_FILES = ("/usr/share/X11/rgb.txt", "/etc/X11/rgb.txt")
_x11_colors = None


def _load_x11_colors():
    """Load color names from the X11 rgb.txt database, if it exists."""
    colors = {}
    for path in X11_RGB_FILES:
        try:
            with open(path, encoding="utf-8", errors="replace") as rgb_file:
                for line in rgb_file:
                    fields = line.split(None, 3)
                    if len(fields) != 4 or not fields[3].strip():
                        continue
                    try:
                        red, green, blue = (int(channel) for channel in fields[:3])
                    except ValueError:
                        continue
                    name = re.sub(r"[\s_-]+", "", fields[3].strip().lower())
                    colors.setdefault(name, (red, green, blue))
            break
        except OSError:
            continue
    return colors


def parse_color(value):
    """Parse a CSS/X11 name or hex color.

    Returns (True, None) for rainbow, or (False, (red, green, blue)).
    """
    text = value.strip()
    if text.lower() == "rainbow":
        return True, None

    match = HEX_COLOR_RE.match(text)
    if match:
        digits = match.group(1)
        if len(digits) == 3:
            digits = "".join(digit * 2 for digit in digits)
        rgb = tuple(int(digits[index:index + 2], 16) for index in (0, 2, 4))
        return False, rgb

    key = re.sub(r"[\s_-]+", "", text.lower())
    if key in EXTRA_COLORS:
        return False, EXTRA_COLORS[key]

    if webcolors is not None:
        try:
            return False, tuple(webcolors.name_to_rgb(key))
        except ValueError:
            pass

    global _x11_colors
    if _x11_colors is None:
        _x11_colors = _load_x11_colors()
    if key in _x11_colors:
        return False, _x11_colors[key]

    raise ValueError(
        f"unknown color {value!r}; use a CSS/X11 name (e.g. orange), "
        "a hex value (e.g. #ff8800), or rainbow"
    )


def frame_starts(num_leds, step, pingpong, rounds):
    """Yield the starting LED index of each frame.

    Without pingpong, each block is visited once. With pingpong, the block
    bounces between the two ends; endpoints are not repeated.
    """
    starts = list(range(0, num_leds, step))
    if not pingpong:
        yield from starts
        return

    if len(starts) == 1:
        # Only one frame fits; hold it.
        if rounds is None:
            while True:
                yield starts[0]
        else:
            for _ in range(rounds):
                yield starts[0]
        return

    index = 0
    direction = 1
    completed_rounds = 0
    while True:
        yield starts[index]
        if direction > 0:
            if index == len(starts) - 1:
                direction = -1
                index -= 1
            else:
                index += 1
        else:
            if index == 0:
                completed_rounds += 1
                if rounds is not None and completed_rounds >= rounds:
                    return
                direction = 1
                index += 1
            else:
                index -= 1


def main():
    parser = argparse.ArgumentParser(
        description="Move one lit pixel (or a 1-5 LED block with --step) along the strip."
    )
    parser.add_argument(
        "--pin",
        type=int,
        default=GPIO_PIN,
        help=f"BCM GPIO pin connected to the strip DIN (default: {GPIO_PIN})",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.05,
        help="extra seconds to pause after each frame (default: 0.05)",
    )
    parser.add_argument(
        "--num-leds",
        type=int,
        default=NUM_LEDS,
        help=f"number of LEDs in the strip (default: {NUM_LEDS})",
    )
    parser.add_argument(
        "--step",
        type=int,
        default=1,
        help=f"LEDs to advance per frame; each frame lights a block of this many "
        f"adjacent LEDs so every LED is covered (1-{MAX_ACTIVE_LEDS}) (default: 1)",
    )
    parser.add_argument(
        "--pingpong",
        action="store_true",
        help="sweep forward, then back, repeating until Ctrl+C",
    )
    parser.add_argument(
        "--rounds",
        type=int,
        default=None,
        help="with --pingpong, stop after this many round trips (default: forever)",
    )
    parser.add_argument(
        "--color",
        default="red",
        help="color of the moving pixel: any CSS/X11 name (e.g. orange), "
        "hex value (#ff8800 or ff8800), or rainbow (default: red)",
    )
    args = parser.parse_args()

    if args.num_leds < 1:
        parser.error("--num-leds must be at least 1")
    if args.delay < 0:
        parser.error("--delay must be non-negative")
    if not 1 <= args.step <= MAX_ACTIVE_LEDS:
        parser.error(
            f"--step must be between 1 and {MAX_ACTIVE_LEDS}; larger jumps "
            "would skip LEDs or exceed the 5-LED safety limit"
        )
    if args.rounds is not None:
        if not args.pingpong:
            parser.error("--rounds requires --pingpong")
        if args.rounds < 1:
            parser.error("--rounds must be at least 1")

    try:
        rainbow, color = parse_color(args.color)
    except ValueError as exc:
        parser.error(str(exc))

    strip = WS2812BStrip(
        pin=args.pin, num_leds=args.num_leds, max_active=MAX_ACTIVE_LEDS
    )
    completed = False

    try:
        strip.clear()
        strip.show()

        if args.step == 1:
            moving = f"one {args.color} LED"
        else:
            moving = f"a {args.step}-LED {args.color} block"
        mode = "pingpong" if args.pingpong else "one-way"
        if args.pingpong and args.rounds is not None:
            mode += f", {args.rounds} round(s)"
        rgb_note = "" if rainbow else f", RGB {color[0]},{color[1]},{color[2]}"
        print(
            f"Sweeping {moving} across {args.num_leds} pixels "
            f"on GPIO {args.pin} ({mode}{rgb_note})..."
        )

        for start in frame_starts(
            args.num_leds, args.step, args.pingpong, args.rounds
        ):
            end = min(start + args.step, args.num_leds)
            strip.clear()
            for index in range(start, end):
                if rainbow:
                    # Map position along the strip to hue, giving a full color cycle.
                    r, g, b = (
                        int(round(channel * 255))
                        for channel in colorsys.hsv_to_rgb(
                            index / args.num_leds, 1.0, 1.0
                        )
                    )
                else:
                    r, g, b = color
                strip.set_pixel(index, r, g, b)
            # Always send the whole strip. Every frame then takes the same time
            # (constant sweep speed) and every pixel is refreshed, so no stale
            # or partially-updated pixels can remain.
            strip.show()
            if args.delay > 0:
                time.sleep(args.delay)

        completed = True
        if rainbow:
            print("Done. The final block is lit in rainbow mode.")
        else:
            print(f"Done. The final block is on {args.color}.")
    except KeyboardInterrupt:
        print("\nInterrupted; clearing the strip.")
    finally:
        if not completed:
            strip.clear()
            strip.show()
        strip.close()


if __name__ == "__main__":
    main()
