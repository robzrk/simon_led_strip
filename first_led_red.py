#!/usr/bin/env python3
"""
WS2812B LED Strip controller for Raspberry Pi 5 using RP1 PIO (/dev/pio0).

Hardware details:
- GPIO Pin: 17 (BCM, physical pin 11) via a 330 ohm series resistor
  (GPIO4 on this Pi is damaged/shorted low, so the strip was moved to GPIO17)
- Strip: WS2812B ECO IC RGB Pixel LED Strip (277 LEDs installed around the
  outside of a window, starting halfway up the left side going clockwise:
  40 left-upper + 59 top + 79 right + 59 bottom + 40 left-lower)
- Power: External 5V 15A power supply (strip 5V is NOT connected to the Pi's 5V
  rail; Pi GND pin 6 shares a common ground with the strip and 5V supply).
- Power Safety: WS2812BStrip enforces a software current limit (default 12A)
  so all 277 LEDs can light safely without overloading the 15A supply.
"""

import argparse
import ctypes
import fcntl
import os
import subprocess
import sys
import time

from window_geometry import (
    BOTTOM_LEDS,
    LEFT_LEDS,
    LEFT_LOWER_LEDS,
    LEFT_UPPER_LEDS,
    NUM_LEDS,
    RIGHT_LEDS,
    TOP_LEDS,
    WindowGeometry,
    get_window_geometry,
)

# Hardware & power-budget constants
HAS_RP1_PIO = os.path.exists("/dev/pio0")
GPIO_PIN = 17 if HAS_RP1_PIO else 18  # Pi 5: GPIO17 (PIO); Pi Zero 2 W: GPIO18 (PWM)
MAX_ACTIVE_LEDS = NUM_LEDS
MAX_CURRENT_MA = 12000  # 12A continuous cap (80%) for the external 5V 15A power supply
LED_CHANNEL_MAX_MA = 20.0  # ~20 mA per R/G/B channel at 255 (~60 mA full white)
LED_IDLE_MA = 1.0          # ~1 mA quiescent current per WS2812B IC

# RP1 PIO ioctl definitions from <misc/rp1_pio_if.h>
PIO_IOC_MAGIC = 102
RP1_PIO_INSTRUCTION_COUNT = 32
RP1_PIO_ORIGIN_ANY = 0xFFFF
RP1_GPIO_FUNC_PIO = 7


def _IOW(magic, nr, struct_type):
    return (1 << 30) | (ctypes.sizeof(struct_type) << 16) | (magic << 8) | nr


def _IOWR(magic, nr, struct_type):
    return (3 << 30) | (ctypes.sizeof(struct_type) << 16) | (magic << 8) | nr


class rp1_pio_sm_config(ctypes.Structure):
    _fields_ = [
        ("clkdiv", ctypes.c_uint32),
        ("execctrl", ctypes.c_uint32),
        ("shiftctrl", ctypes.c_uint32),
        ("pinctrl", ctypes.c_uint32),
    ]


class rp1_pio_add_program_args(ctypes.Structure):
    _fields_ = [
        ("num_instrs", ctypes.c_uint16),
        ("origin", ctypes.c_uint16),
        ("instrs", ctypes.c_uint16 * RP1_PIO_INSTRUCTION_COUNT),
    ]


class rp1_pio_remove_program_args(ctypes.Structure):
    _fields_ = [
        ("num_instrs", ctypes.c_uint16),
        ("origin", ctypes.c_uint16),
    ]


class rp1_pio_sm_claim_args(ctypes.Structure):
    _fields_ = [
        ("mask", ctypes.c_uint16),
    ]


class rp1_pio_sm_init_args(ctypes.Structure):
    _fields_ = [
        ("sm", ctypes.c_uint16),
        ("initial_pc", ctypes.c_uint16),
        ("config", rp1_pio_sm_config),
    ]


class rp1_pio_sm_set_pindirs_args(ctypes.Structure):
    _fields_ = [
        ("sm", ctypes.c_uint16),
        ("rsvd", ctypes.c_uint16),
        ("dirs", ctypes.c_uint32),
        ("mask", ctypes.c_uint32),
    ]


class rp1_pio_sm_set_enabled_args(ctypes.Structure):
    _fields_ = [
        ("mask", ctypes.c_uint16),
        ("enable", ctypes.c_uint8),
        ("rsvd", ctypes.c_uint8),
    ]


class rp1_pio_sm_put_args(ctypes.Structure):
    _fields_ = [
        ("sm", ctypes.c_uint16),
        ("blocking", ctypes.c_uint8),
        ("rsvd", ctypes.c_uint8),
        ("data", ctypes.c_uint32),
    ]


class rp1_pio_sm_clear_fifos_args(ctypes.Structure):
    _fields_ = [
        ("sm", ctypes.c_uint16),
    ]


class rp1_pio_sm_fifo_state_args(ctypes.Structure):
    _fields_ = [
        ("sm", ctypes.c_uint16),
        ("tx", ctypes.c_uint8),
        ("rsvd", ctypes.c_uint8),
        ("level", ctypes.c_uint16),
        ("empty", ctypes.c_uint8),
        ("full", ctypes.c_uint8),
    ]


class rp1_gpio_init_args(ctypes.Structure):
    _fields_ = [
        ("gpio", ctypes.c_uint16),
    ]


class rp1_gpio_set_function_args(ctypes.Structure):
    _fields_ = [
        ("gpio", ctypes.c_uint16),
        ("fn", ctypes.c_uint16),
    ]


PIO_IOC_ADD_PROGRAM = _IOW(PIO_IOC_MAGIC, 11, rp1_pio_add_program_args)
PIO_IOC_REMOVE_PROGRAM = _IOW(PIO_IOC_MAGIC, 12, rp1_pio_remove_program_args)
PIO_IOC_SM_CLAIM = _IOW(PIO_IOC_MAGIC, 20, rp1_pio_sm_claim_args)
PIO_IOC_SM_UNCLAIM = _IOW(PIO_IOC_MAGIC, 21, rp1_pio_sm_claim_args)
PIO_IOC_SM_INIT = _IOW(PIO_IOC_MAGIC, 30, rp1_pio_sm_init_args)
PIO_IOC_SM_SET_PINDIRS = _IOW(PIO_IOC_MAGIC, 36, rp1_pio_sm_set_pindirs_args)
PIO_IOC_SM_SET_ENABLED = _IOW(PIO_IOC_MAGIC, 37, rp1_pio_sm_set_enabled_args)
PIO_IOC_SM_PUT = _IOW(PIO_IOC_MAGIC, 41, rp1_pio_sm_put_args)
PIO_IOC_SM_FIFO_STATE = _IOWR(PIO_IOC_MAGIC, 44, rp1_pio_sm_fifo_state_args)
PIO_IOC_SM_DRAIN_TX = _IOW(PIO_IOC_MAGIC, 45, rp1_pio_sm_clear_fifos_args)
PIO_IOC_GPIO_INIT = _IOW(PIO_IOC_MAGIC, 50, rp1_gpio_init_args)
PIO_IOC_GPIO_SET_FUNCTION = _IOW(PIO_IOC_MAGIC, 51, rp1_gpio_set_function_args)


def _import_rpi_ws281x():
    """Import rpi_ws281x, checking SUDO_USER's user site-packages if run via sudo."""
    try:
        import rpi_ws281x
        return rpi_ws281x
    except ImportError:
        sudo_user = os.environ.get("SUDO_USER")
        if sudo_user:
            import pwd
            try:
                home = pwd.getpwnam(sudo_user).pw_dir
                ver = f"{sys.version_info.major}.{sys.version_info.minor}"
                user_site = os.path.join(home, ".local", "lib", f"python{ver}", "site-packages")
                if os.path.isdir(user_site) and user_site not in sys.path:
                    sys.path.insert(0, user_site)
                import rpi_ws281x
                return rpi_ws281x
            except (KeyError, ImportError):
                pass
        raise


class WS2812BStrip:
    """
    Controls a WS2812B LED strip on either:
      - Raspberry Pi 5 via RP1 PIO (/dev/pio0, default GPIO 17)
      - Raspberry Pi Zero 2 W / Pi 3 / Pi 4 via rpi_ws281x PWM/PCM (default GPIO 18)
    Enforces a software current limit (default 12A) for the external 5V 15A supply.
    """

    # Standard Pico / RP1 PIO WS2812 program (T1=2, T2=5, T3=3 -> 10 cycles/bit)
    WS2812_PROGRAM = [
        0x6221,  # 0: out x, 1       side 0 [2]
        0x1123,  # 1: jmp !x, 3      side 1 [1]
        0x1400,  # 2: jmp 0          side 1 [4]
        0xA442,  # 3: nop            side 0 [4]
    ]

    def __init__(
        self,
        pin=GPIO_PIN,
        num_leds=NUM_LEDS,
        max_active=None,
        max_current_ma=MAX_CURRENT_MA,
    ):
        self.pin = pin
        self.num_leds = num_leds
        self.max_active = max_active
        self.max_current_ma = max_current_ma
        self.pixels = [(0, 0, 0)] * num_leds

        self.fd = None
        self.sm = None
        self.offset = None
        self._ws_strip = None
        self._ws_color = None
        self.backend = None

        if os.path.exists("/dev/pio0"):
            self.backend = "rp1_pio"
            self.fd = os.open("/dev/pio0", os.O_RDWR)
            self._init_pio()
        else:
            self.backend = "rpi_ws281x"
            self._init_rpi_ws281x()

    def _init_rpi_ws281x(self):
        # On Pi Zero 2 W / Pi 3 / Pi 4, PWM/PCM requires root (/dev/mem).
        # If passwordless sudo is configured, transparently re-exec under sudo
        # so the user can run `python3 holiday_window.py` without typing sudo.
        if (
            os.geteuid() != 0
            and self.pin != 10
            and not os.environ.get("LED_STRIP_AUTO_SUDO")
        ):
            try:
                res = subprocess.run(
                    ["sudo", "-n", "true"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                )
                if res.returncode == 0:
                    env = os.environ.copy()
                    env["LED_STRIP_AUTO_SUDO"] = "1"
                    os.execvpe(
                        "sudo",
                        ["sudo", "-n", "-E", sys.executable, *sys.argv],
                        env,
                    )
            except (OSError, subprocess.SubprocessError):
                pass

        try:
            ws = _import_rpi_ws281x()
        except ImportError as exc:
            raise RuntimeError(
                "RP1 PIO (/dev/pio0) not found and rpi_ws281x is not installed. "
                "Install it with: pip3 install --break-system-packages rpi_ws281x"
            ) from exc

        # Channel 1 is required for PWM1 pins (GPIO 13, 19); channel 0 for GPIO 18, 12, 21, 10
        channel = 1 if self.pin in (13, 19) else 0
        self._ws_color = ws.Color
        self._ws_strip = ws.PixelStrip(
            self.num_leds,
            self.pin,
            freq_hz=800000,
            dma=10,
            invert=False,
            brightness=255,
            channel=channel,
            strip_type=ws.WS2811_STRIP_GRB,
        )
        try:
            self._ws_strip.begin()
        except RuntimeError as exc:
            raise RuntimeError(
                f"Failed to initialize rpi_ws281x on GPIO {self.pin}. "
                "On Pi Zero 2 W, PWM/PCM requires root (run with sudo) and a supported pin "
                "(e.g. GPIO 18 / pin 12, GPIO 12 / pin 32, or GPIO 21 / pin 40)."
            ) from exc

    def _init_pio(self):
        # 1. Claim an available PIO state machine
        claim = rp1_pio_sm_claim_args(mask=0)
        self.sm = fcntl.ioctl(self.fd, PIO_IOC_SM_CLAIM, claim)

        # 2. Load the WS2812 PIO program
        prog = rp1_pio_add_program_args()
        prog.num_instrs = len(self.WS2812_PROGRAM)
        prog.origin = RP1_PIO_ORIGIN_ANY
        for i, instr in enumerate(self.WS2812_PROGRAM):
            prog.instrs[i] = instr
        self.offset = fcntl.ioctl(self.fd, PIO_IOC_ADD_PROGRAM, prog)

        # 3. Initialize GPIO pin for PIO
        fcntl.ioctl(
            self.fd,
            PIO_IOC_GPIO_SET_FUNCTION,
            rp1_gpio_set_function_args(gpio=self.pin, fn=RP1_GPIO_FUNC_PIO),
        )

        # 4. Set pin direction to output
        pindirs = rp1_pio_sm_set_pindirs_args(
            sm=self.sm, rsvd=0, dirs=(1 << self.pin), mask=(1 << self.pin)
        )
        fcntl.ioctl(self.fd, PIO_IOC_SM_SET_PINDIRS, pindirs)

        # 5. Configure state machine for 800kHz WS2812B (10 cycles/bit = 8MHz SM clock)
        # RP1 clk_sys = 200MHz -> clkdiv = 200MHz / 8MHz = 25
        clkdiv = 25 << 16
        wrap_bottom = self.offset
        wrap_top = self.offset + len(self.WS2812_PROGRAM) - 1
        # SIDE_EN is bit 30 of execctrl (0 because our program always sidesets)
        execctrl = (wrap_top << 12) | (wrap_bottom << 7)
        # FJOIN_TX=1 (bit 30), PULL_THRESH=24 (bits 25..29), AUTOPULL=1 (bit 17), OUT_SHIFTDIR=0 (left, bit 19)
        shiftctrl = (1 << 30) | (24 << 25) | (1 << 17)
        # SIDESET_COUNT=1 (bits 29..31), SIDESET_BASE=pin (bits 10..14)
        pinctrl = (1 << 29) | (self.pin << 10)

        cfg = rp1_pio_sm_config(
            clkdiv=clkdiv,
            execctrl=execctrl,
            shiftctrl=shiftctrl,
            pinctrl=pinctrl,
        )
        init_args = rp1_pio_sm_init_args(
            sm=self.sm, initial_pc=self.offset, config=cfg
        )
        fcntl.ioctl(self.fd, PIO_IOC_SM_INIT, init_args)

        # 6. Enable the state machine
        enable_args = rp1_pio_sm_set_enabled_args(
            mask=(1 << self.sm), enable=1, rsvd=0
        )
        fcntl.ioctl(self.fd, PIO_IOC_SM_SET_ENABLED, enable_args)

        # Pre-allocate ioctl argument structs reused on every show()
        self._put_args = rp1_pio_sm_put_args(sm=self.sm, blocking=1, rsvd=0, data=0)
        self._fifo_state = rp1_pio_sm_fifo_state_args(sm=self.sm, tx=1, rsvd=0)

    def set_pixel(self, index, r, g, b):
        if not (0 <= index < self.num_leds):
            raise IndexError(f"LED index {index} out of range (0..{self.num_leds - 1})")
        self.pixels[index] = (int(r) & 0xFF, int(g) & 0xFF, int(b) & 0xFF)

    def clear(self):
        self.pixels = [(0, 0, 0)] * self.num_leds

    def show(self, count=None):
        if self.max_active is not None:
            active_count = sum(1 for (r, g, b) in self.pixels if (r or g or b))
            if active_count > self.max_active:
                raise RuntimeError(
                    f"SAFETY VIOLATION: Attempted to turn on {active_count} LEDs; "
                    f"maximum allowed is {self.max_active}."
                )

        if count is None or count >= self.num_leds:
            pixels = self.pixels
        else:
            pixels = self.pixels[: max(0, int(count))]

        # Software current limiter: scale brightness proportionally if the frame
        # would exceed max_current_ma (default 12A for the 5V 15A supply).
        scale = 1.0
        if self.max_current_ma is not None and pixels:
            idle_ma = len(pixels) * LED_IDLE_MA
            channel_sum = sum(r + g + b for r, g, b in pixels)
            led_ma = channel_sum * (LED_CHANNEL_MAX_MA / 255.0)
            if idle_ma + led_ma > self.max_current_ma and led_ma > 0.0:
                budget_ma = max(0.0, self.max_current_ma - idle_ma)
                scale = budget_ma / led_ma

        if self.backend == "rpi_ws281x":
            ws_strip = self._ws_strip
            ws_color = self._ws_color
            if scale < 1.0:
                for i, (r, g, b) in enumerate(pixels):
                    ws_strip.setPixelColor(
                        i, ws_color(int(r * scale), int(g * scale), int(b * scale))
                    )
            else:
                for i, (r, g, b) in enumerate(pixels):
                    ws_strip.setPixelColor(i, ws_color(r, g, b))
            ws_strip.show()
            return

        put_args = self._put_args
        fd = self.fd
        ioctl = fcntl.ioctl
        if scale < 1.0:
            for r, g, b in pixels:
                r = int(r * scale)
                g = int(g * scale)
                b = int(b * scale)
                # WS2812B uses GRB byte order, shifted left by 8 bits for 32-bit MSB-first PIO shift
                put_args.data = ((g << 16) | (r << 8) | b) << 8
                ioctl(fd, PIO_IOC_SM_PUT, put_args)
        else:
            for r, g, b in pixels:
                # WS2812B uses GRB byte order, shifted left by 8 bits for 32-bit MSB-first PIO shift
                put_args.data = ((g << 16) | (r << 8) | b) << 8
                ioctl(fd, PIO_IOC_SM_PUT, put_args)

        # Wait for the state machine to consume every queued word. Do NOT use
        # PIO_IOC_SM_DRAIN_TX here: it empties the FIFO by pulling and
        # discarding pending entries, which silently drops the last few
        # pixels of every frame.
        fifo_state = self._fifo_state
        while True:
            ioctl(fd, PIO_IOC_SM_FIFO_STATE, fifo_state)
            if fifo_state.empty:
                break
            time.sleep(0.00001)

        # The FIFO is empty once the final word has moved into the output
        # shift register. Wait for that word to finish shifting (24 bits at
        # 1.25 us each = 30 us) plus the WS2812B latch/reset time (>50 us).
        time.sleep(0.0003)

    def close(self):
        if self._ws_strip is not None:
            self._ws_strip = None
        if self.fd is not None:
            if self.sm is not None:
                try:
                    fcntl.ioctl(
                        self.fd,
                        PIO_IOC_SM_SET_ENABLED,
                        rp1_pio_sm_set_enabled_args(
                            mask=(1 << self.sm), enable=0, rsvd=0
                        ),
                    )
                except OSError:
                    pass
                try:
                    fcntl.ioctl(
                        self.fd,
                        PIO_IOC_SM_UNCLAIM,
                        rp1_pio_sm_claim_args(mask=(1 << self.sm)),
                    )
                except OSError:
                    pass
                self.sm = None
            if self.offset is not None:
                try:
                    fcntl.ioctl(
                        self.fd,
                        PIO_IOC_REMOVE_PROGRAM,
                        rp1_pio_remove_program_args(
                            num_instrs=len(self.WS2812_PROGRAM), origin=self.offset
                        ),
                    )
                except OSError:
                    pass
                self.offset = None
            os.close(self.fd)
            self.fd = None


def main():
    parser = argparse.ArgumentParser(description="Turn on the first WS2812B LED in red.")
    parser.add_argument(
        "--pin",
        type=int,
        default=GPIO_PIN,
        help=f"BCM GPIO pin connected to the strip DIN (default: {GPIO_PIN})",
    )
    args = parser.parse_args()

    strip = WS2812BStrip(pin=args.pin, num_leds=NUM_LEDS)
    try:
        # Clear all LEDs first, then turn on ONLY the first LED (index 0) in RED
        strip.clear()
        strip.set_pixel(0, 255, 0, 0)  # (R=255, G=0, B=0)
        strip.show()
        print(
            f"Success: First LED (index 0) is now ON (Red) on GPIO {args.pin}. "
            "All other LEDs are OFF."
        )
    finally:
        # Release the PIO state machine; the pin stays low so the strip latches the state
        strip.close()


if __name__ == "__main__":
    main()
