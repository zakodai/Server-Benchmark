/*
 * svbench native memory probe
 * ---------------------------
 * Portable single-threaded C11 helper for two measurements that are not
 * meaningful in a Python loop:
 *
 *   chase  --size-mb N --steps N   dependent-load pointer chase (latency)
 *   stream --size-mb N --loops N   STREAM-style triad (single-thread bandwidth)
 *
 * No compiler-specific flags are required beyond -O2.  The binary prints a
 * single JSON object and exits non-zero on allocation/argument errors.
 *
 * This file is compiled at runtime by svbench and cached; it touches no files.
 */

#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#endif

#include <errno.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <malloc.h>
#include <windows.h>
static double monotonic_seconds(void) {
    LARGE_INTEGER frequency;
    LARGE_INTEGER counter;
    QueryPerformanceFrequency(&frequency);
    QueryPerformanceCounter(&counter);
    return (double)counter.QuadPart / (double)frequency.QuadPart;
}
static void *aligned_alloc_bytes(size_t alignment, size_t size) {
    return _aligned_malloc(size, alignment);
}
static void aligned_free_bytes(void *ptr) { _aligned_free(ptr); }
#else
#include <time.h>
static double monotonic_seconds(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}
static void *aligned_alloc_bytes(size_t alignment, size_t size) {
    void *ptr = NULL;
    if (posix_memalign(&ptr, alignment, size) != 0) {
        return NULL;
    }
    return ptr;
}
static void aligned_free_bytes(void *ptr) { free(ptr); }
#endif

#define CACHE_LINE 64u

static uint64_t rng_state = 0x9e3779b97f4a7c15ULL;
static uint64_t xorshift64(void) {
    uint64_t x = rng_state;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    rng_state = x;
    return x;
}

static int parse_size(const char *text, size_t *value) {
    char *end = NULL;
    errno = 0;
    unsigned long long parsed = strtoull(text, &end, 10);
    if (errno != 0 || end == text || *end != '\0' || parsed == 0) {
        return 0;
    }
    *value = (size_t)parsed;
    return 1;
}

static int parse_u64(const char *text, uint64_t *value) {
    char *end = NULL;
    errno = 0;
    unsigned long long parsed = strtoull(text, &end, 10);
    if (errno != 0 || end == text || *end != '\0' || parsed == 0) {
        return 0;
    }
    *value = (uint64_t)parsed;
    return 1;
}

static int measure_chase(size_t size_mb, uint64_t steps) {
    size_t size = size_mb * 1024u * 1024u;
    size_t nodes = size / CACHE_LINE;
    if (nodes < 16 || nodes > (size_t)UINT32_MAX) {
        fprintf(stderr, "invalid size for chase\n");
        return 2;
    }
    char *base = (char *)aligned_alloc_bytes(CACHE_LINE, nodes * CACHE_LINE);
    uint32_t *order = (uint32_t *)malloc(nodes * sizeof(uint32_t));
    if (base == NULL || order == NULL) {
        fprintf(stderr, "allocation failed\n");
        aligned_free_bytes(base);
        free(order);
        return 3;
    }
    for (size_t i = 0; i < nodes; ++i) {
        order[i] = (uint32_t)i;
        base[i * CACHE_LINE] = (char)(i & 0xff);
    }
    /* Fisher-Yates shuffle so consecutive cache lines are not adjacent. */
    for (size_t i = nodes - 1; i > 0; --i) {
        size_t j = (size_t)(xorshift64() % (i + 1));
        uint32_t tmp = order[i];
        order[i] = order[j];
        order[j] = tmp;
    }
    for (size_t i = 0; i < nodes; ++i) {
        uint32_t current = order[i];
        uint32_t next = order[(i + 1) % nodes];
        memcpy(base + (size_t)current * CACHE_LINE, &next, sizeof(next));
    }

    uint32_t index = order[0];
    uint64_t sink = 0;
    /* Warm the page table and branch predictors; result is discarded. */
    for (uint64_t i = 0; i < 1000000 && i < steps; ++i) {
        index = *(uint32_t *)(base + (size_t)index * CACHE_LINE);
    }
    double start = monotonic_seconds();
    for (uint64_t i = 0; i < steps; ++i) {
        index = *(uint32_t *)(base + (size_t)index * CACHE_LINE);
    }
    double elapsed = monotonic_seconds() - start;
    sink += index;
    double ns_per_access = (elapsed * 1e9) / (double)steps;

    printf("{\"metric\":\"latency_ns\",\"value\":%.4f,\"steps\":%" PRIu64
           ",\"size_mb\":%zu,\"elapsed_s\":%.6f,\"sink\":%" PRIu64 "}\n",
           ns_per_access, steps, size_mb, elapsed, sink);

    free(order);
    aligned_free_bytes(base);
    return 0;
}

static int measure_stream(size_t size_mb, int loops) {
    size_t count = (size_mb * 1024u * 1024u) / sizeof(double);
    if (count < 1024) {
        fprintf(stderr, "invalid size for stream\n");
        return 2;
    }
    double *a = (double *)aligned_alloc_bytes(CACHE_LINE, count * sizeof(double));
    double *b = (double *)aligned_alloc_bytes(CACHE_LINE, count * sizeof(double));
    double *c = (double *)aligned_alloc_bytes(CACHE_LINE, count * sizeof(double));
    if (a == NULL || b == NULL || c == NULL) {
        fprintf(stderr, "allocation failed\n");
        aligned_free_bytes(a);
        aligned_free_bytes(b);
        aligned_free_bytes(c);
        return 3;
    }
    for (size_t i = 0; i < count; ++i) {
        a[i] = 1.0 + (double)(i & 1023) * 0.5;
        b[i] = 2.0 + (double)(i % 97);
        c[i] = 0.0;
    }
    const double scalar = 1.2345;
    double start = monotonic_seconds();
    for (int loop = 0; loop < loops; ++loop) {
        for (size_t i = 0; i < count; ++i) {
            c[i] = a[i] + scalar * b[i];
        }
    }
    double elapsed = monotonic_seconds() - start;
    /* Consume the result so the loop cannot be removed by the optimizer. */
    double checksum = 0.0;
    for (size_t i = 0; i < count; i += 4096) {
        checksum += c[i];
    }
    double bytes = (double)size_mb * 1024.0 * 1024.0 * 3.0 * (double)loops;
    double mb_s = (bytes / (1024.0 * 1024.0)) / elapsed;

    printf("{\"metric\":\"triad_mb_s\",\"value\":%.4f,\"loops\":%d,\"size_mb\":%zu,"
           "\"elapsed_s\":%.6f,\"checksum\":%.6f}\n",
           mb_s, loops, size_mb, elapsed, checksum);

    aligned_free_bytes(a);
    aligned_free_bytes(b);
    aligned_free_bytes(c);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s chase|stream [--size-mb N] [--steps N] [--loops N]\n", argv[0]);
        return 2;
    }
    size_t size_mb = 256;
    uint64_t steps = 20000000ULL;
    int loops = 4;
    for (int i = 2; i < argc; ++i) {
        if (strcmp(argv[i], "--size-mb") == 0 && i + 1 < argc) {
            if (!parse_size(argv[++i], &size_mb)) {
                fprintf(stderr, "invalid --size-mb\n");
                return 2;
            }
        } else if (strcmp(argv[i], "--steps") == 0 && i + 1 < argc) {
            if (!parse_u64(argv[++i], &steps)) {
                fprintf(stderr, "invalid --steps\n");
                return 2;
            }
        } else if (strcmp(argv[i], "--loops") == 0 && i + 1 < argc) {
            char *end = NULL;
            long parsed = strtol(argv[++i], &end, 10);
            if (end == argv[i] || *end != '\0' || parsed < 1 || parsed > 1000) {
                fprintf(stderr, "invalid --loops\n");
                return 2;
            }
            loops = (int)parsed;
        } else {
            fprintf(stderr, "unknown argument: %s\n", argv[i]);
            return 2;
        }
    }
    if (size_mb < 16 || size_mb > 8192) {
        fprintf(stderr, "--size-mb must be between 16 and 8192\n");
        return 2;
    }
    if (steps < 1000) {
        fprintf(stderr, "--steps must be >= 1000\n");
        return 2;
    }
    if (strcmp(argv[1], "chase") == 0) {
        return measure_chase(size_mb, steps);
    }
    if (strcmp(argv[1], "stream") == 0) {
        return measure_stream(size_mb, loops);
    }
    fprintf(stderr, "unknown mode: %s\n", argv[1]);
    return 2;
}
