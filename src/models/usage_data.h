#pragma once
#include <stdint.h>
#include <stdbool.h>

struct UsageBlock {
    uint8_t utilization;   // 0–100 usage percentage
    char    resetsAt[32];  // ISO 8601 reset timestamp, empty if unknown
    bool    available;     // false if this tier is not on the account plan
};

// Whether Claude Code is working right now (reported by the proxy via hooks).
// ACT_UNKNOWN = no data (legacy mode, old proxy, or hooks not set up) → pill hidden.
enum ClaudeActivity : uint8_t { ACT_UNKNOWN = 0, ACT_IDLE, ACT_RUNNING };

struct UsageData {
    bool       valid;
    bool       stale;
    uint8_t    activity;       // ClaudeActivity
    char       timestamp[20];  // Taipei time (UTC+8) of last fetch, e.g. "14:32:05"; "--:--:--" before NTP sync
    char       model[24];      // current model display name, e.g. "Fable"
    uint16_t   nextRefreshSec; // seconds until the proxy next fetches fresh (0 if unknown)
    UsageBlock fiveHour;
    UsageBlock sevenDay;
    UsageBlock sevenDayOpus;
};
