/**
 * gpio_pdm_audio.c - Real-Time 1 MHz 2nd-Order Sigma-Delta (PDM) Audio DAC
 * on Raspberry Pi Zero 2 W / Pi 3 / Pi 4 using /dev/gpiomem + ARMv8 CNTVCT_EL0.
 *
 * Designed to drive an RC low-pass filter + LM386N-1 speaker on ANY BCM GPIO
 * pin (e.g. GPIO 17 = physical pin 11) without conflicting with rpi_ws281x
 * PWM LEDs on GPIO 18 (physical pin 12).
 *
 * Uses a producer thread to read 16-bit signed mono PCM from stdin into a
 * lock-free ring buffer, and a SCHED_FIFO real-time consumer pinned to CPU 3
 * timed by the 19.2 MHz ARMv8 hardware counter (CNTVCT_EL0).
 *
 * Build:
 *   gcc -O3 -pthread gpio_pdm_audio.c -lm -o gpio_pdm_audio
 *
 * Usage:
 *   ./gpio_pdm_audio [gpio_pin] [sample_rate] [gain]
 */

#define _GNU_SOURCE
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>

#define DEFAULT_GPIO 21
#define DEFAULT_SAMPLE_RATE 22050
#define DEFAULT_GAIN 0.50f
#define PDM_BIT_RATE_HZ 1000000.0  /* 1.0 MHz PDM bit rate -> OSR ~45 @ 22050 Hz */

#define RING_SIZE 65536            /* Power of 2 (~3 seconds of 22050 Hz PCM) */
#define RING_MASK (RING_SIZE - 1)

/* BCM2835/2837 GPIO register word offsets (each word = 4 bytes) */
#define GPFSEL0_OFFSET 0
#define GPSET0_OFFSET  7   /* 0x1C / 4 */
#define GPCLR0_OFFSET  10  /* 0x28 / 4 */

static volatile sig_atomic_t g_stop = 0;

static int16_t g_ring[RING_SIZE];
static _Atomic uint32_t g_write_idx = 0;
static _Atomic uint32_t g_read_idx = 0;
static _Atomic int g_eof = 0;

static void handle_signal(int sig) {
    (void)sig;
    g_stop = 1;
}

static inline uint64_t read_cntfrq(void) {
    uint64_t val;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(val));
    return val;
}

static inline uint64_t read_cntvct(void) {
    uint64_t val;
    __asm__ volatile("mrs %0, cntvct_el0" : "=r"(val));
    return val;
}

static inline uint32_t xorshift32(uint32_t *state) {
    uint32_t x = *state;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    *state = x;
    return x;
}

static void *reader_thread(void *arg) {
    (void)arg;
    int16_t chunk[1024];
    while (!g_stop) {
        size_t n = fread(chunk, sizeof(int16_t), 1024, stdin);
        if (n == 0) {
            break;
        }
        size_t pos = 0;
        while (pos < n && !g_stop) {
            uint32_t w = atomic_load_explicit(&g_write_idx, memory_order_relaxed);
            uint32_t r = atomic_load_explicit(&g_read_idx, memory_order_acquire);
            uint32_t used = w - r;
            uint32_t avail = RING_SIZE - 1 - used;
            if (avail == 0) {
                usleep(2000);
                continue;
            }
            size_t to_copy = n - pos;
            if (to_copy > avail) to_copy = avail;
            for (size_t i = 0; i < to_copy; i++) {
                g_ring[(w + i) & RING_MASK] = chunk[pos + i];
            }
            atomic_store_explicit(&g_write_idx, w + (uint32_t)to_copy, memory_order_release);
            pos += to_copy;
        }
    }
    atomic_store_explicit(&g_eof, 1, memory_order_release);
    return NULL;
}

int main(int argc, char **argv) {
    unsigned int gpio = DEFAULT_GPIO;
    int sample_rate = DEFAULT_SAMPLE_RATE;
    float gain = DEFAULT_GAIN;

    if (argc > 1) gpio = (unsigned int)strtoul(argv[1], NULL, 0);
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
    if (gain < 0.005f) gain = 0.005f;
    if (gain > 0.62f) gain = 0.62f;

    signal(SIGINT, handle_signal);
    signal(SIGTERM, handle_signal);

    int mem_fd = open("/dev/gpiomem", O_RDWR | O_SYNC);
    if (mem_fd < 0) {
        perror("open /dev/gpiomem");
        return 1;
    }

    volatile uint32_t *gpio_regs = (volatile uint32_t *)mmap(
        NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED, mem_fd, 0
    );
    close(mem_fd);
    if (gpio_regs == MAP_FAILED) {
        perror("mmap /dev/gpiomem");
        return 1;
    }

    /* Configure GPIO pin as output (GPFSEL bits = 001) */
    unsigned int fsel_reg = GPFSEL0_OFFSET + (gpio / 10);
    unsigned int fsel_shift = (gpio % 10) * 3;
    uint32_t reg_val = gpio_regs[fsel_reg];
    reg_val &= ~(7u << fsel_shift);
    reg_val |= (1u << fsel_shift);
    gpio_regs[fsel_reg] = reg_val;

    const uint32_t pin_mask = 1u << gpio;
    gpio_regs[GPCLR0_OFFSET] = pin_mask;

    /* Start stdin reader thread before elevating this thread */
    pthread_t rthread;
    if (pthread_create(&rthread, NULL, reader_thread, NULL) != 0) {
        perror("pthread_create");
        munmap((void *)gpio_regs, 4096);
        return 1;
    }

    /* Pre-buffer a tiny amount (~25 ms) so playback starts glitch-free */
    uint32_t prebuf = (uint32_t)(sample_rate / 40);
    while (!g_stop && !atomic_load_explicit(&g_eof, memory_order_acquire)) {
        uint32_t w = atomic_load_explicit(&g_write_idx, memory_order_acquire);
        uint32_t r = atomic_load_explicit(&g_read_idx, memory_order_relaxed);
        if ((w - r) >= prebuf) break;
        usleep(1000);
    }

    /* Pin audio thread to CPU 3 (if available) and request SCHED_FIFO RT priority */
    long ncpus = sysconf(_SC_NPROCESSORS_ONLN);
    if (ncpus > 1) {
        cpu_set_t cpuset;
        CPU_ZERO(&cpuset);
        CPU_SET((int)(ncpus - 1), &cpuset);
        sched_setaffinity(0, sizeof(cpuset), &cpuset);
    }
    struct sched_param sp;
    sp.sched_priority = 60;
    sched_setscheduler(0, SCHED_FIFO, &sp);

    uint64_t cntfrq = read_cntfrq();
    int osr = (int)llround(PDM_BIT_RATE_HZ / (double)sample_rate);
    if (osr < 24) osr = 24;
    double actual_pdm_hz = (double)sample_rate * (double)osr;
    double ticks_per_bit = (double)cntfrq / actual_pdm_hz;

    float prev_sample = 0.0f;
    float int1 = 0.0f;
    float int2 = 0.0f;
    float y = 1.0f;
    uint32_t rng = 0x9E3779B9u;
    const float inv_osr = 1.0f / (float)osr;
    const float scale = gain / 32768.0f;

    double next_tick = (double)read_cntvct();
    uint32_t last_bit = 0;

    while (!g_stop) {
        uint32_t r = atomic_load_explicit(&g_read_idx, memory_order_relaxed);
        uint32_t w = atomic_load_explicit(&g_write_idx, memory_order_acquire);
        if (r == w) {
            if (atomic_load_explicit(&g_eof, memory_order_acquire)) {
                break;
            }
            usleep(500);
            next_tick = (double)read_cntvct();
            continue;
        }

        int16_t raw = g_ring[r & RING_MASK];
        atomic_store_explicit(&g_read_idx, r + 1, memory_order_release);

        float target = (float)raw * scale;
        if (target > 0.62f) target = 0.62f;
        else if (target < -0.62f) target = -0.62f;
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

            next_tick += ticks_per_bit;
            uint64_t target_tick = (uint64_t)next_tick;
            uint64_t now = read_cntvct();
            if (now > target_tick + (uint64_t)(ticks_per_bit * 32.0)) {
                /* Recover smoothly if kernel preempted briefly */
                next_tick = (double)now;
            } else {
                while (now < target_tick) {
                    now = read_cntvct();
                }
            }

            if (bit != last_bit) {
                if (bit) {
                    gpio_regs[GPSET0_OFFSET] = pin_mask;
                } else {
                    gpio_regs[GPCLR0_OFFSET] = pin_mask;
                }
                last_bit = bit;
            }
        }
        prev_sample = target;
    }

    /* Drive GPIO low cleanly on exit */
    gpio_regs[GPCLR0_OFFSET] = pin_mask;
    g_stop = 1;
    pthread_join(rthread, NULL);
    munmap((void *)gpio_regs, 4096);
    return 0;
}
