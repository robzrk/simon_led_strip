#!/usr/bin/env python3
"""4-sided window frame geometry for the 277-LED WS2812B strip.

Physical layout (installed around the outside of a rectangular window):
  - Total LEDs: 277 (300 - 23)
  - Start point (index 0): halfway up the left side, going clockwise:
      * left_upper :   0 ..  39  (40 LEDs, mid-left -> top-left)
      * top        :  40 ..  98  (59 LEDs, top-left -> top-right)
      * right      :  99 .. 177  (79 LEDs, top-right -> bottom-right)
      * bottom     : 178 .. 236  (59 LEDs, bottom-right -> bottom-left)
      * left_lower : 237 .. 276  (40 LEDs, bottom-left -> mid-left)
  - Full sides:
      * Top    : 59 LEDs
      * Right  : 79 LEDs
      * Bottom : 59 LEDs
      * Left   : 80 LEDs (40 lower + 40 upper)
"""

import math

NUM_LEDS = 277
BOTTOM_LEDS = 59
TOP_LEDS = 59
RIGHT_LEDS = 79
LEFT_UPPER_LEDS = 40
LEFT_LOWER_LEDS = 40
LEFT_LEDS = LEFT_UPPER_LEDS + LEFT_LOWER_LEDS  # 80


class WindowGeometry:
    """Precomputed side lists, corners, and 2D coordinates for a 4-sided window strip."""

    def __init__(self, num_leds=NUM_LEDS, bottom_leds=BOTTOM_LEDS):
        self.num_leds = max(4, int(num_leds))

        if self.num_leds == NUM_LEDS and bottom_leds == BOTTOM_LEDS:
            lu = LEFT_UPPER_LEDS
            top_n = TOP_LEDS
            right_n = RIGHT_LEDS
            bot_n = BOTTOM_LEDS
            ll = LEFT_LOWER_LEDS
        else:
            # Scale proportionally for non-default --num-leds values
            scale_factor = self.num_leds / float(NUM_LEDS)
            bot_n = max(1, int(round(bottom_leds * scale_factor)))
            top_n = bot_n
            rem = max(2, self.num_leds - top_n - bot_n)
            left_n = (rem + 1) // 2
            right_n = max(1, rem - left_n)
            # Re-balance in case of tiny num_leds
            while top_n + right_n + bot_n + left_n > self.num_leds and top_n > 1:
                top_n -= 1
                if top_n + right_n + bot_n + left_n > self.num_leds and bot_n > 1:
                    bot_n -= 1
            while top_n + right_n + bot_n + left_n < self.num_leds:
                left_n += 1
            lu = left_n // 2
            ll = left_n - lu

        self.left_upper_len = lu
        self.top_len = top_n
        self.right_len = right_n
        self.bottom_len = bot_n
        self.left_lower_len = ll
        self.left_len = lu + ll

        # Segment index lists along the strip (clockwise)
        i0 = 0
        i1 = i0 + lu
        i2 = i1 + top_n
        i3 = i2 + right_n
        i4 = i3 + bot_n
        i5 = min(self.num_leds, i4 + ll)

        self.left_upper = list(range(i0, i1))
        self.top = list(range(i1, i2))              # left -> right (clockwise)
        self.right = list(range(i2, i3))            # top -> bottom (clockwise)
        self.bottom = list(range(i3, i4))           # right -> left (clockwise)
        self.left_lower = list(range(i4, i5))       # bottom -> mid-left (clockwise)

        # Convenient directional views of each side
        self.top_l2r = self.top
        self.top_r2l = list(reversed(self.top))
        self.bottom_r2l = self.bottom
        self.bottom_l2r = list(reversed(self.bottom))
        self.right_t2b = self.right
        self.right_b2t = list(reversed(self.right))
        self.left = self.left_lower + self.left_upper      # bottom -> top (clockwise)
        self.left_b2t = self.left
        self.left_t2b = list(reversed(self.left))

        # Clockwise side groupings (0=top, 1=right, 2=bottom, 3=left)
        self.side_names = ("top", "right", "bottom", "left")
        self.sides_cw = (self.top, self.right, self.bottom, self.left)
        self.sides = {
            "top": self.top,
            "right": self.right,
            "bottom": self.bottom,
            "left": self.left,
        }
        self.side_sets = tuple(set(s) for s in self.sides_cw)

        # Corner indices (first LED of each side going clockwise)
        self.corner_tl = self.top[0] if self.top else 0
        self.corner_tr = self.right[0] if self.right else 0
        self.corner_br = self.bottom[0] if self.bottom else 0
        self.corner_bl = self.left_lower[0] if self.left_lower else 0
        self.corners_cw = (
            self.corner_tl,
            self.corner_tr,
            self.corner_br,
            self.corner_bl,
        )
        self.corner_coords = (
            (-1.0, 1.0),   # top-left
            (1.0, 1.0),    # top-right
            (1.0, -1.0),   # bottom-right
            (-1.0, -1.0),  # bottom-left
        )

        # Midpoint LED of each side
        self.top_center = self.top[len(self.top) // 2] if self.top else 0
        self.right_center = self.right[len(self.right) // 2] if self.right else 0
        self.bottom_center = self.bottom[len(self.bottom) // 2] if self.bottom else 0
        self.left_center = self.left[len(self.left) // 2] if self.left else 0

        # Per-LED 2D coordinates and metadata
        # Normalized: x in [-1, 1] (left=-1, right=+1), y in [-1, 1] (bottom=-1, top=+1)
        self.x = [0.0] * self.num_leds
        self.y = [0.0] * self.num_leds
        # Aspect-corrected coords (height=1.0, width=top_len/avg_vert_len)
        avg_v = max(1.0, 0.5 * (self.left_len + self.right_len))
        self.aspect = self.top_len / avg_v
        self.ax = [0.0] * self.num_leds
        self.ay = [0.0] * self.num_leds
        # Clockwise angle in [0, 2*pi) where 0 = top-center (12 o'clock)
        self.angle = [0.0] * self.num_leds
        # Side index (0=top, 1=right, 2=bottom, 3=left) and position [0..1] along side
        self.side_of = [0] * self.num_leds
        self.side_pos = [0.0] * self.num_leds
        # Distance to nearest corner in normalized (x, y) space [0..1]
        self.corner_dist = [0.0] * self.num_leds

        def _set_led(idx, x, y, side_idx, pos_norm):
            if not (0 <= idx < self.num_leds):
                return
            self.x[idx] = x
            self.y[idx] = y
            ax = x * self.aspect
            ay = y
            self.ax[idx] = ax
            self.ay[idx] = ay
            # Clockwise angle from +Y (top center)
            ang = math.atan2(ax, ay)
            if ang < 0.0:
                ang += 2.0 * math.pi
            self.angle[idx] = ang
            self.side_of[idx] = side_idx
            self.side_pos[idx] = pos_norm
            self.corner_dist[idx] = min(
                math.hypot(x - cx, y - cy) for cx, cy in self.corner_coords
            )

        # Fill left_upper (side 3 = left, y from 0 -> +1)
        for k, idx in enumerate(self.left_upper):
            frac = (k + 0.5) / max(1, len(self.left_upper))
            y = frac  # 0..1
            pos = 0.5 + 0.5 * frac
            _set_led(idx, -1.0, y, 3, pos)

        # Fill top (side 0 = top, x from -1 -> +1)
        for k, idx in enumerate(self.top):
            frac = (k + 0.5) / max(1, len(self.top))
            x = -1.0 + 2.0 * frac
            _set_led(idx, x, 1.0, 0, frac)

        # Fill right (side 1 = right, y from +1 -> -1)
        for k, idx in enumerate(self.right):
            frac = (k + 0.5) / max(1, len(self.right))
            y = 1.0 - 2.0 * frac
            _set_led(idx, 1.0, y, 1, frac)

        # Fill bottom (side 2 = bottom, x from +1 -> -1)
        for k, idx in enumerate(self.bottom):
            frac = (k + 0.5) / max(1, len(self.bottom))
            x = 1.0 - 2.0 * frac
            _set_led(idx, x, -1.0, 2, frac)

        # Fill left_lower (side 3 = left, y from -1 -> 0)
        for k, idx in enumerate(self.left_lower):
            frac = (k + 0.5) / max(1, len(self.left_lower))
            y = -1.0 + frac
            pos = 0.5 * frac
            _set_led(idx, -1.0, y, 3, pos)


_GEOM_CACHE = {}


def get_window_geometry(num_leds=NUM_LEDS, bottom_leds=BOTTOM_LEDS):
    """Return a cached WindowGeometry instance for the given LED count."""
    key = (int(num_leds), int(bottom_leds))
    geom = _GEOM_CACHE.get(key)
    if geom is None:
        geom = WindowGeometry(num_leds=key[0], bottom_leds=key[1])
        _GEOM_CACHE[key] = geom
    return geom
