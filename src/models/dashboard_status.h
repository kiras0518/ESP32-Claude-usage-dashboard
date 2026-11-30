#pragma once

#include <stdint.h>

enum DashboardState : uint8_t {
    DASH_IDLE = 0,
    DASH_THINKING,
    DASH_WORKING,
    DASH_DONE,
    DASH_ERROR,
};

struct DashboardStatus {
    uint32_t revision;
    uint32_t elapsedSec;
    uint32_t updatedAgoSec;
    uint32_t contextTokens;
    uint32_t contextWindow;
    uint32_t metricsAgeSec;
    uint16_t tasksDone;
    uint16_t tasksTotal;
    uint8_t  activeCount;
    uint8_t  state;
    uint8_t  contextPct;
    bool     metricsAvailable;
    char project[41];
    char model[33];
    char tool[25];
    char target[73];
    char message[121];
};
