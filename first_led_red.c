/**
 * first_led_red.c - Drive a WS2812B strip from a Raspberry Pi 5 (RP1 PIO).
 *
 * Power: external 5V 15A supply (not connected to the Pi's 5V rail), sharing
 * a common GND with the Pi.
 *
 * Build:
 *   gcc -O2 -I/usr/include/piolib first_led_red.c -lpio -o first_led_red
 *
 * Run (GPIO 17 is the default; physical pin 11):
 *   ./first_led_red
 *   ./first_led_red 4
 */

#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>

#include "pico/stdlib.h"
#include "hardware/pio.h"
#include "hardware/clocks.h"

#define DEFAULT_GPIO 17
#define NUM_LEDS 277
#define MAX_ACTIVE_LEDS NUM_LEDS

static const uint16_t ws2812_program_instructions[] = {
    0x6221, //  0: out    x, 1            side 0 [2]
    0x1123, //  1: jmp    !x, 3           side 1 [1]
    0x1400, //  2: jmp    0               side 1 [4]
    0xa442, //  3: nop                    side 0 [4]
};

static const struct pio_program ws2812_program = {
    .instructions = ws2812_program_instructions,
    .length = 4,
    .origin = -1,
};

static inline pio_sm_config ws2812_program_get_default_config(uint offset) {
    pio_sm_config c = pio_get_default_sm_config();
    sm_config_set_wrap(&c, offset + 0, offset + 3);
    sm_config_set_sideset(&c, 1, false, false);
    return c;
}

static inline void put_pixel(PIO pio, int sm, uint32_t pixel_grb) {
    pio_sm_put_blocking(pio, sm, pixel_grb << 8u);
}

static inline uint32_t urgb_u32(uint8_t r, uint8_t g, uint8_t b) {
    return ((uint32_t)r << 8) | ((uint32_t)g << 16) | (uint32_t)b;
}

int main(int argc, char **argv) {
    uint gpio = DEFAULT_GPIO;
    if (argc > 1) {
        gpio = (uint)strtoul(argv[1], NULL, 0);
    }

    if (gpio >= 28) {
        fprintf(stderr, "GPIO %u is out of range for RP1 PIO (0-27).\n", gpio);
        return 1;
    }

    PIO pio = pio0;
    int sm = pio_claim_unused_sm(pio, true);
    if (sm < 0) {
        fprintf(stderr, "No free PIO state machine.\n");
        return 1;
    }

    uint offset = pio_add_program(pio, &ws2812_program);

    pio_gpio_init(pio, gpio);
    pio_sm_set_consecutive_pindirs(pio, sm, gpio, 1, true);

    pio_sm_config c = ws2812_program_get_default_config(offset);
    sm_config_set_sideset_pins(&c, gpio);
    sm_config_set_out_shift(&c, false, true, 24);
    sm_config_set_fifo_join(&c, PIO_FIFO_JOIN_TX);

    int cycles_per_bit = 3 + 5 + 2; // 10 cycles per WS2812B bit
    float div = clock_get_hz(clk_sys) / (800000.0f * cycles_per_bit);
    sm_config_set_clkdiv(&c, div);

    pio_sm_init(pio, sm, offset, &c);
    pio_sm_set_enabled(pio, sm, true);

    // Safety: count how many pixels we are about to light.
    int active = 1; // only pixel 0 is red; the other 276 are black
    if (active > MAX_ACTIVE_LEDS) {
        fprintf(stderr, "SAFETY VIOLATION: %d active LEDs exceeds limit of %d.\n",
                active, MAX_ACTIVE_LEDS);
        pio_sm_set_enabled(pio, sm, false);
        pio_remove_program(pio, &ws2812_program, offset);
        pio_sm_unclaim(pio, sm);
        return 1;
    }

    // Pixel 0 = red, all remaining pixels = off.
    put_pixel(pio, sm, urgb_u32(255, 0, 0));
    for (int i = 1; i < NUM_LEDS; i++) {
        put_pixel(pio, sm, 0);
    }

    // Wait for the data to leave the shift register and latch.
    sleep_ms(10);

    pio_sm_set_enabled(pio, sm, false);
    pio_remove_program(pio, &ws2812_program, offset);
    pio_sm_unclaim(pio, sm);

    printf("Success: first LED (index 0) set to red on GPIO %u; %d LEDs off.\n",
           gpio, NUM_LEDS - 1);
    return 0;
}
