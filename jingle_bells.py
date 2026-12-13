#!/usr/bin/env python3
"""Play the opening melody of Jingle Bells on Raspberry Pi 5 via hardware-timed RP1 PIO PWM.

Hardware wiring:
  - LM386N-1 pin 6 -> Pi 5V (physical pin 2)
  - LM386N-1 pins 2, 4 -> Pi GND (physical pin 6)
  - LM386N-1 pin 3 -> Pi GPIO18 (physical pin 12) via 100nF capacitor
    with a 10k ohm resistor from LM386 pin 3 to GND
  - LM386N-1 pin 5 -> 220uF capacitor (+ toward pin 5) -> 8 ohm, 1W speaker (+)
  - Speaker (-) -> GND

Uses Raspberry Pi 5's RP1 PIO hardware (/dev/pio0) for zero-jitter,
crystal-clear tones without Linux software-PWM scheduling crackle.
Coexists cleanly with the WS2812B LED strip on GPIO17 (uses a separate SM).
"""

import argparse
import ctypes
import fcntl
import os
import time

from first_led_red import (
    PIO_IOC_ADD_PROGRAM,
    PIO_IOC_GPIO_SET_FUNCTION,
    PIO_IOC_MAGIC,
    PIO_IOC_REMOVE_PROGRAM,
    PIO_IOC_SM_CLAIM,
    PIO_IOC_SM_INIT,
    PIO_IOC_SM_SET_ENABLED,
    PIO_IOC_SM_SET_PINDIRS,
    PIO_IOC_SM_UNCLAIM,
    RP1_GPIO_FUNC_PIO,
    RP1_PIO_ORIGIN_ANY,
    _IOW,
    rp1_gpio_set_function_args,
    rp1_pio_add_program_args,
    rp1_pio_remove_program_args,
    rp1_pio_sm_claim_args,
    rp1_pio_sm_config,
    rp1_pio_sm_init_args,
    rp1_pio_sm_set_enabled_args,
    rp1_pio_sm_set_pindirs_args,
)

GPIO_PIN = 18  # BCM 18 (physical pin 12)
RP1_CLK_SYS_HZ = 200_000_000.0


class rp1_pio_sm_set_clkdiv_args(ctypes.Structure):
    _fields_ = [
        ("sm", ctypes.c_uint16),
        ("div_int", ctypes.c_uint16),
        ("div_frac", ctypes.c_uint8),
        ("rsvd", ctypes.c_uint8),
    ]


class rp1_pio_sm_set_pins_args(ctypes.Structure):
    _fields_ = [
        ("sm", ctypes.c_uint16),
        ("rsvd", ctypes.c_uint16),
        ("values", ctypes.c_uint32),
        ("mask", ctypes.c_uint32),
    ]


PIO_IOC_SM_SET_CLKDIV = _IOW(PIO_IOC_MAGIC, 34, rp1_pio_sm_set_clkdiv_args)
PIO_IOC_SM_SET_PINS = _IOW(PIO_IOC_MAGIC, 35, rp1_pio_sm_set_pins_args)

# Standard equal-temperament note frequencies (Hz, A4 = 440 Hz)
NOTES = {
    "REST": 0.0,
    "C4": 261.63,
    "D4": 293.66,
    "E4": 329.63,
    "F4": 349.23,
    "G4": 392.00,
    "A4": 440.00,
    "B4": 493.88,
    "C5": 523.25,
    "D5": 587.33,
    "E5": 659.25,
    "F5": 698.46,
    "G5": 783.99,
    "A5": 880.00,
}

# Opening melody of Jingle Bells (chorus) in C major: (note_name, beats)
JINGLE_BELLS = [
    # "Jin-gle bells, jin-gle bells,"
    ("E5", 1.0), ("E5", 1.0), ("E5", 2.0),
    ("E5", 1.0), ("E5", 1.0), ("E5", 2.0),
    # "jin-gle all the way!"
    ("E5", 1.0), ("G5", 1.0), ("C5", 1.5), ("D5", 0.5), ("E5", 3.5), ("REST", 0.5),
    # "Oh what fun it is to ride"
    ("F5", 1.0), ("F5", 1.0), ("F5", 1.5), ("F5", 0.5),
    ("F5", 1.0), ("E5", 1.0), ("E5", 1.0), ("E5", 0.5), ("E5", 0.5),
    # "in a one-horse o-pen sleigh!"
    ("E5", 1.0), ("D5", 1.0), ("D5", 1.0), ("E5", 1.0), ("D5", 2.0), ("G5", 2.0),
    # "Jin-gle bells, jin-gle bells,"
    ("E5", 1.0), ("E5", 1.0), ("E5", 2.0),
    ("E5", 1.0), ("E5", 1.0), ("E5", 2.0),
    # "jin-gle all the way!"
    ("E5", 1.0), ("G5", 1.0), ("C5", 1.5), ("D5", 0.5), ("E5", 3.5), ("REST", 0.5),
    # "Oh what fun it is to ride"
    ("F5", 1.0), ("F5", 1.0), ("F5", 1.5), ("F5", 0.5),
    ("F5", 1.0), ("E5", 1.0), ("E5", 1.0), ("E5", 0.5), ("E5", 0.5),
    # "in a one-horse o-pen sleigh!"
    ("G5", 1.0), ("G5", 1.0), ("F5", 1.0), ("D5", 1.0), ("C5", 4.0),
]


def volume_to_duty(volume):
    """Map a 1..100 volume slider logarithmically to 0.15%..50.0% PWM duty cycle."""
    v = max(1.0, min(100.0, float(volume)))
    return 0.15 * ((50.0 / 0.15) ** ((v - 1.0) / 99.0))


class PIOTonePlayer:
    """Hardware-timed square/PWM tone generator on Raspberry Pi 5 RP1 PIO."""

    def __init__(self, pin=GPIO_PIN, duty_cycle=1.0):
        self.pin = pin
        # Build a relocation-free PIO loop:
        #   0:    set pins, 1 [hi_cycles - 1]
        #   1..N: set pins, 0 [31]  (repeated for very low duty cycles down to 0.15%)
        duty = max(0.15, min(50.0, float(duty_cycle)))
        if duty >= 3.0:
            lo_cycles = 32
            hi_cycles = max(1, min(32, int(round(lo_cycles * duty / (100.0 - duty)))))
            lo_instrs = [0xE000 | ((lo_cycles - 1) << 8)]
        else:
            hi_cycles = 1
            lo_needed = max(32, min(640, int(round((100.0 - duty) / duty))))
            full_blocks = lo_needed // 32
            rem = lo_needed % 32
            lo_instrs = [0xFF00] * full_blocks  # set pins, 0 [31] (32 cycles each)
            if rem > 0 and len(lo_instrs) < 20:
                lo_instrs.append(0xE000 | ((rem - 1) << 8))
            lo_cycles = full_blocks * 32 + (rem if len(lo_instrs) > full_blocks else 0)

        self.total_cycles = hi_cycles + lo_cycles
        self.actual_duty = 100.0 * hi_cycles / self.total_cycles
        self.program = [0xE001 | ((hi_cycles - 1) << 8)] + lo_instrs

        self.fd = os.open("/dev/pio0", os.O_RDWR)
        self.sm = None
        self.offset = None
        self._init_pio()

    def _init_pio(self):
        claim = rp1_pio_sm_claim_args(mask=0)
        self.sm = fcntl.ioctl(self.fd, PIO_IOC_SM_CLAIM, claim)

        prog = rp1_pio_add_program_args()
        prog.num_instrs = len(self.program)
        prog.origin = RP1_PIO_ORIGIN_ANY
        for i, instr in enumerate(self.program):
            prog.instrs[i] = instr
        self.offset = fcntl.ioctl(self.fd, PIO_IOC_ADD_PROGRAM, prog)

        fcntl.ioctl(
            self.fd,
            PIO_IOC_GPIO_SET_FUNCTION,
            rp1_gpio_set_function_args(gpio=self.pin, fn=RP1_GPIO_FUNC_PIO),
        )
        fcntl.ioctl(
            self.fd,
            PIO_IOC_SM_SET_PINDIRS,
            rp1_pio_sm_set_pindirs_args(
                sm=self.sm, rsvd=0, dirs=(1 << self.pin), mask=(1 << self.pin)
            ),
        )

        wrap_bottom = self.offset
        wrap_top = self.offset + len(self.program) - 1
        execctrl = (wrap_top << 12) | (wrap_bottom << 7)
        # SET_COUNT = 1 (bits 26..28), SET_BASE = pin (bits 5..9)
        pinctrl = (1 << 26) | (self.pin << 5)
        cfg = rp1_pio_sm_config(
            clkdiv=(1000 << 16),
            execctrl=execctrl,
            shiftctrl=0,
            pinctrl=pinctrl,
        )
        fcntl.ioctl(
            self.fd,
            PIO_IOC_SM_INIT,
            rp1_pio_sm_init_args(sm=self.sm, initial_pc=self.offset, config=cfg),
        )
        self.silence()

    def set_frequency(self, freq_hz):
        if freq_hz <= 0.0:
            self.silence()
            return
        div = RP1_CLK_SYS_HZ / (freq_hz * self.total_cycles)
        div_int = max(1, min(65535, int(div)))
        div_frac = max(0, min(255, int(round((div - div_int) * 256.0))))
        if div_frac == 256:
            div_int = min(65535, div_int + 1)
            div_frac = 0
        fcntl.ioctl(
            self.fd,
            PIO_IOC_SM_SET_CLKDIV,
            rp1_pio_sm_set_clkdiv_args(
                sm=self.sm, div_int=div_int, div_frac=div_frac, rsvd=0
            ),
        )
        fcntl.ioctl(
            self.fd,
            PIO_IOC_SM_SET_ENABLED,
            rp1_pio_sm_set_enabled_args(mask=(1 << self.sm), enable=1, rsvd=0),
        )

    def silence(self):
        fcntl.ioctl(
            self.fd,
            PIO_IOC_SM_SET_ENABLED,
            rp1_pio_sm_set_enabled_args(mask=(1 << self.sm), enable=0, rsvd=0),
        )
        fcntl.ioctl(
            self.fd,
            PIO_IOC_SM_SET_PINS,
            rp1_pio_sm_set_pins_args(
                sm=self.sm, rsvd=0, values=0, mask=(1 << self.pin)
            ),
        )

    def play_tone(self, freq_hz, duration_s, gap_ratio=0.18):
        if freq_hz <= 0.0:
            self.silence()
            time.sleep(duration_s)
            return
        gap_s = min(0.08, duration_s * gap_ratio)
        sound_s = max(0.01, duration_s - gap_s)
        self.set_frequency(freq_hz)
        time.sleep(sound_s)
        self.silence()
        if gap_s > 0:
            time.sleep(gap_s)

    def close(self):
        if self.fd is not None:
            if self.sm is not None:
                try:
                    self.silence()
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
                            num_instrs=len(self.program), origin=self.offset
                        ),
                    )
                except OSError:
                    pass
                self.offset = None
            os.close(self.fd)
            self.fd = None


def main():
    parser = argparse.ArgumentParser(
        description="Play Jingle Bells on Raspberry Pi 5 via hardware-timed RP1 PIO PWM."
    )
    parser.add_argument(
        "--pin",
        type=int,
        default=GPIO_PIN,
        help=f"BCM GPIO pin connected to the LM386 input (default: {GPIO_PIN})",
    )
    parser.add_argument(
        "--volume",
        type=float,
        default=25.0,
        help="Volume from 1 (quietest) to 100 (loudest), default: 25",
    )
    parser.add_argument(
        "--duty",
        type=float,
        default=None,
        help="Optional explicit PWM duty cycle in percent (0.15-50, overrides --volume)",
    )
    parser.add_argument(
        "--tempo",
        type=float,
        default=140.0,
        help="Tempo in beats per minute (default: 140)",
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="Number of times to play (0 = loop until Ctrl+C, default: 1)",
    )
    args = parser.parse_args()

    if not (1.0 <= args.volume <= 100.0):
        parser.error("--volume must be between 1 and 100")
    if args.duty is not None and not (0.15 <= args.duty <= 50.0):
        parser.error("--duty must be between 0.15 and 50.0")
    if args.tempo <= 0:
        parser.error("--tempo must be positive")
    if args.repeat < 0:
        parser.error("--repeat must be 0 or greater")

    duty = args.duty if args.duty is not None else volume_to_duty(args.volume)
    beat_seconds = 60.0 / args.tempo
    player = PIOTonePlayer(pin=args.pin, duty_cycle=duty)
    try:
        print(
            f"Playing Jingle Bells on GPIO{args.pin} via RP1 PIO "
            f"(tempo={args.tempo:.0f} BPM, volume={args.volume:.0f}, duty={player.actual_duty:.2f}%)..."
        )
        played = 0
        while args.repeat == 0 or played < args.repeat:
            for note_name, beats in JINGLE_BELLS:
                player.play_tone(NOTES[note_name], beats * beat_seconds)
            played += 1
            if args.repeat == 0 or played < args.repeat:
                time.sleep(beat_seconds * 2.0)
        print("Done!")
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        player.close()


if __name__ == "__main__":
    main()
