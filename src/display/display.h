#pragma once

#include <stdint.h>
#include "../models/usage_data.h"
#include "../models/dashboard_status.h"
#include "../storage/settings.h"

bool displayInit();
void displayShowStatus(const char* msg);
void displayShowError(const char* msg);
void displayUpdate(const UsageData& usage, const DashboardStatus& status,
                   const Settings& settings, bool statusReachable, bool proxyConfigured);
bool displayHasData();
void displayShowStale();
void displayTick();
void displaySetBrightness(uint8_t pct);
void displayTopShort();
void displayBottomShort();
void displayShowAck(const char* message);
const char* displayScreenName();
