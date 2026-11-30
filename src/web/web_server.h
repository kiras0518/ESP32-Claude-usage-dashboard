#pragma once
#include "../models/usage_data.h"
#include "../models/dashboard_status.h"

void webServerStart(UsageData& usageData);
void webServerUpdateDashboard(const UsageData& usage, const DashboardStatus& status,
                              bool reachable, bool proxyConfigured);
bool webServerConsumeSettingsChanged();
void webServerTick();
