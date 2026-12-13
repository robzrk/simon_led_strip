/**
 * pio_pdm_audio.c - Hardware-DMA 4 MHz 2nd-Order Sigma-Delta (PDM) Audio DAC
 * on Raspberry Pi 5 RP1 PIO.
 *
 * Uses a 2nd-order Sigma-Delta modulator at ~4.0 MHz (OSR ~181 @ 22050 Hz)
 * streamed via RP1 hardware DMA (`pio_sm_config_xfer` / `pio_sm_xfer_data`).
 * 2nd-order noise shaping pushes quantization noise far above 20 kHz
 * (>85 dB in-band SNR), eliminating the hiss/whine of 1st-order PDM.
 *
 * Build:
 *   gcc -O3 -I/usr/include/piolib pio_pdm_audio.c -lpio -lm -o pio_pdm_audio
 *
 * Usage:
 *   ./pio_pdm_audio [gpio_pin] [sample_rate] [gain]
 */

#include <math.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#include "pico/stdlib.h"
#include "hardware/pio.h"
#include "hardware/clocks.h"

#define DEFAULT_GPIO 18
#define DEFAULT_SAMPLE_RATE 22050
#define DEFAULT_GAIN 0.50f
#define PDM_BIT_RATE_HZ 4000000.0f  /* 4.0 MHz PDM bit clock -> OSR ~181 */
#define DMA_BUF_WORDS 8192          /* 32 KB per DMA transfer (~65 ms @ 4 MHz) */
#define DMA_BUF_BYTES (DMA_BUF_WORDS * 4)
#define DMA_BUF_COUNT 4             /* 4 queued DMA buffers = ~260 ms headroom */
#define PCM_CHUNK_SAMPLES 512

static volatile sig_atomic_t g_stop = 0;

static void handle_signal(int sig) {
    (void)sig;
    g_stop = 1;
}

/* 1-instruction PIO program: shift 1 bit MSB-first directly to GPIO out. */
static const uint16_t pdm_program_instructions[] = {
    0x6001, /* 0: out pins, 1 */
};

static const struct pio_program pdm_program = {
    .instructions = pdm_program_instructions,
    .length = 1,
    .origin = -1,
};

static inline uint32_t xorshift32(uint32_t *state) {
    uint32_t x = *state;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    *state = x;
    return x;
}

int main(int argc, char **argv) {
    uint gpio = DEFAULT_GPIO;
    int sample_rate = DEFAULT_SAMPLE_RATE;
    float gain = DEFAULT_GAIN;

    if (argc > 1) gpio = (uint)strtoul(argv[1], NULL, 0);
    if (argc > 2) sample_rate = atoi(argv[2]);
    if (argc > 3) gain = strtof(argv[3], NULL);

    if (gpio >= 28) {
        fprintf(stderr, "GPIO %u out of range (0-27).\n", gpio);
        return 1;
    }
    if (sample_rate < 4000 || sample_rate > 96000) {
        fprintf(stderr, "Sample rate %d out of range.\n", sample_rate);
        return 1;
    }
    /* 2nd-order Sigma-Delta stays rock-solid stable up to |x| <= 0.65 */
    if (gain < 0.005f) gain = 0.005f;
    if (gain > 0.62f) gain = 0.62f;

    signal(SIGINT, handle_signal);
    signal(SIGTERM, handle_signal);

    PIO pio = pio0;
    int sm = pio_claim_unused_sm(pio, true);
    if (sm < 0) {
        fprintf(stderr, "No free PIO state machine on pio0.\n");
        return 1;
    }

    uint offset = pio_add_program(pio, &pdm_program);
    pio_gpio_init(pio, gpio);
    pio_sm_set_consecutive_pindirs(pio, sm, gpio, 1, true);

    pio_sm_config c = pio_get_default_sm_config();
    sm_config_set_wrap(&c, offset, offset);
    sm_config_set_out_pins(&c, gpio, 1);
    sm_config_set_out_shift(&c, false, true, 32);
    sm_config_set_fifo_join(&c, PIO_FIFO_JOIN_TX);

    float clk_hz = (float)clock_get_hz(clk_sys);
    int osr = (int)roundf(PDM_BIT_RATE_HZ / (float)sample_rate);
    if (osr < 64) osr = 64;
    float actual_pdm_hz = (float)sample_rate * (float)osr;
    float div = clk_hz / actual_pdm_hz;
    if (div < 1.0f) div = 1.0f;
    sm_config_set_clkdiv(&c, div);

    pio_sm_init(pio, sm, offset, &c);

    int rc = pio_sm_config_xfer(pio, sm, PIO_DIR_TO_SM, DMA_BUF_BYTES, DMA_BUF_COUNT);
    if (rc < 0) {
        fprintf(stderr, "pio_sm_config_xfer failed: %d\n", rc);
        pio_remove_program(pio, &pdm_program, offset);
        pio_sm_unclaim(pio, sm);
        return 1;
    }

    pio_sm_set_enabled(pio, sm, true);

    int16_t pcm_buf[PCM_CHUNK_SAMPLES];
    uint32_t dma_words[DMA_BUF_WORDS];
    size_t dma_idx = 0;

    float prev_sample = 0.0f;
    float int1 = 0.0f;
    float int2 = 0.0f;
    float y = 1.0f;
    uint32_t word = 0;
    int bit_count = 0;
    uint32_t rng = 0x9E3779B9u;
    const float inv_osr = 1.0f / (float)osr;
    const float scale = gain / 32768.0f;

    while (!g_stop) {
        size_t n = fread(pcm_buf, sizeof(int16_t), PCM_CHUNK_SAMPLES, stdin);
        if (n == 0) {
            break;
        }
        for (size_t i = 0; i < n && !g_stop; i++) {
            float target = (float)pcm_buf[i] * scale;
            if (target > 0.62f) target = 0.62f;
            if (target < -0.62f) target = -0.62f;
            float delta = (target - prev_sample) * inv_osr;
            float cur = prev_sample;

            for (int k = 0; k < osr; k++) {
                cur += delta;
                /* 2nd-order CIFB Sigma-Delta modulator with gentle TPDF dither */
                int1 += cur - y;
                int2 += int1 - y;
                if (int1 > 4.0f) int1 = 4.0f;
                else if (int1 < -4.0f) int1 = -4.0f;
                if (int2 > 4.0f) int2 = 4.0f;
                else if (int2 < -4.0f) int2 = -4.0f;

                float d1 = (float)(xorshift32(&rng) & 0xFFFF) / 65536.0f;
                float d2 = (float)(xorshift32(&rng) & 0xFFFF) / 65536.0f;
                float dither = (d1 - d2) * 0.01f;

                uint32_t bit;
                if (int2 + dither >= 0.0f) {
                    bit = 1;
                    y = 1.0f;
                } else {
                    bit = 0;
                    y = -1.0f;
                }
                word = (word << 1) | bit;
                if (++bit_count == 32) {
                    dma_words[dma_idx++] = word;
                    word = 0;
                    bit_count = 0;
                    if (dma_idx == DMA_BUF_WORDS) {
                        pio_sm_xfer_data(pio, sm, PIO_DIR_TO_SM, DMA_BUF_BYTES, dma_words);
                        dma_idx = 0;
                    }
                }
            }
            prev_sample = target;
        }
    }

    if (!g_stop) {
        if (bit_count > 0) {
            while (bit_count < 32) {
                word = (word << 1) | (bit_count & 1);
                bit_count++;
            }
            dma_words[dma_idx++] = word;
        }
        if (dma_idx > 0) {
            pio_sm_xfer_data(pio, sm, PIO_DIR_TO_SM, (uint)(dma_idx * 4), dma_words);
        }
        sleep_ms(70);
    }

    pio_sm_set_enabled(pio, sm, false);
    pio_sm_set_pins_with_mask(pio, sm, 0, 1u << gpio);
    pio_remove_program(pio, &pdm_program, offset);
    pio_sm_unclaim(pio, sm);
    return 0;
}
