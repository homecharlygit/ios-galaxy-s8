#pragma once
#include <stdint.h>

/* dream2: the S8+ (STM FTS8 at 0x49) instead of the S8 (S6SY761 at 0x48). */
void touch_probe(void (*kv)(const char *, uint64_t), void (*out)(const char *), int dream2);
void battery_probe(void (*kv)(const char *, uint64_t), void (*out)(const char *));
