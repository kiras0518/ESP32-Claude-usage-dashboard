#include <Arduino.h>
#include <WiFi.h>
#include <time.h>
#include "config/config.h"
#include "models/usage_data.h"
#include "models/dashboard_status.h"
#include "storage/settings.h"
#include "display/display.h"
#include "network/wifi_manager.h"
#include "services/api_service.h"
#include "web/web_server.h"

struct NetworkSnapshot {
    UsageData usage;
    DashboardStatus status;
    uint32_t generation;
    uint32_t lastStatusSuccess;
};

static UsageData g_usageData = {};
static NetworkSnapshot g_net = {};
static SemaphoreHandle_t g_netMutex = nullptr;
static bool g_ntpStarted = false;
static uint32_t g_networkStarted = 0;
volatile bool g_forceRefresh = false;

static void publishUsage(const UsageData& usage) {
    xSemaphoreTake(g_netMutex, portMAX_DELAY);
    g_net.usage = usage;
    g_net.generation++;
    xSemaphoreGive(g_netMutex);
}

static void publishStatus(const DashboardStatus& status) {
    xSemaphoreTake(g_netMutex, portMAX_DELAY);
    g_net.status = status;
    g_net.lastStatusSuccess = millis();
    g_net.generation++;
    xSemaphoreGive(g_netMutex);
}

static void networkTask(void*) {
    uint32_t lastUsageFetch = 0;
    uint32_t lastStatusFetch = 0;
    bool firstUsage = true;
    for (;;) {
        uint32_t now = millis();
        Settings settings = settingsGet();
        if (WiFi.status() == WL_CONNECTED) {
            if (settings.proxyUrl[0] && now - lastStatusFetch >= 1000) {
                lastStatusFetch = now;
                DashboardStatus status = {};
                if (apiFetchProxyStatus(status, settings.proxyUrl, settings.proxyToken))
                    publishStatus(status);
            }

            bool forced = g_forceRefresh;
            if (forced) g_forceRefresh = false;
            if (firstUsage || forced || now - lastUsageFetch >= settings.refreshMs) {
                firstUsage = false;
                lastUsageFetch = now;
                UsageData usage = {};
                bool ok = false;
                if (settings.proxyUrl[0]) {
                    ok = apiFetchProxy(usage, settings.proxyUrl, settings.proxyToken, forced);
                } else if (settings.sessionKey[0]) {
                    bool hadOrg = settings.orgId[0] != '\0';
                    ok = apiFetch(usage, settings.sessionKey, settings.orgId, sizeof(settings.orgId));
                    if (!hadOrg && settings.orgId[0]) settingsSave(settings);
                }
                if (ok) publishUsage(usage);
                else {
                    xSemaphoreTake(g_netMutex, portMAX_DELAY);
                    if (g_net.usage.valid) {
                        g_net.usage.stale = true;
                        g_net.generation++;
                    }
                    xSemaphoreGive(g_netMutex);
                }
            }
        }
        vTaskDelay(pdMS_TO_TICKS(50));
    }
}

struct ButtonState {
    explicit ButtonState(uint8_t value) : pin(value) {}
    uint8_t pin;
    bool raw = false;
    bool down = false;
    bool handled = false;
    uint32_t changedAt = 0;
    uint32_t pressedAt = 0;
};

static_assert(PIN_BTN_TOP == PIN_BTN_KEY && PIN_BTN_BOTTOM == PIN_BTN_BOOT,
              "Landscape button mapping must match the physical display edges");
static ButtonState g_top(PIN_BTN_TOP);
static ButtonState g_bottom(PIN_BTN_BOTTOM);
static uint8_t g_brightnessIndex = 0;
static const uint8_t BRIGHTNESS[] = { 100, 60, 25, 5 };

static void sampleButton(ButtonState& button, uint32_t now) {
    bool raw = digitalRead(button.pin) == LOW;
    if (raw != button.raw) { button.raw = raw; button.changedAt = now; }
    if (raw == button.down || now - button.changedAt < 25) return;
    button.down = raw;
    if (raw) {
        button.pressedAt = now;
        button.handled = false;
    } else if (!button.handled) {
        if (&button == &g_top) displayTopShort();
        else displayBottomShort();
        button.handled = true;
    }
}

static void updateButtons(uint32_t now) {
    sampleButton(g_top, now);
    sampleButton(g_bottom, now);
    if (g_top.down && g_bottom.down) {
        g_top.handled = g_bottom.handled = true;
        return;
    }
    if (g_top.down && !g_top.handled && now - g_top.pressedAt >= 1000) {
        g_top.handled = true;
        g_forceRefresh = true;
        displayShowAck("Refreshing");
    }
    if (g_bottom.down && !g_bottom.handled && now - g_bottom.pressedAt >= 1000) {
        g_bottom.handled = true;
        g_brightnessIndex = (g_brightnessIndex + 1) % (sizeof(BRIGHTNESS) / sizeof(BRIGHTNESS[0]));
        displaySetBrightness(BRIGHTNESS[g_brightnessIndex]);
        char message[24]; snprintf(message, sizeof(message), "Brightness %u%%", BRIGHTNESS[g_brightnessIndex]);
        displayShowAck(message);
    }
}

void setup() {
    Serial.begin(115200);
    delay(500);
    pinMode(PIN_BTN_BOOT, INPUT_PULLUP);
    pinMode(PIN_BTN_KEY, INPUT_PULLUP);
    settingsInit();

    if (!displayInit()) Serial.println("[Display] LCD init failed — sprite allocation needs PSRAM");
    displayShowStatus("Booting...");
    wifiStart();

    const Settings settings = settingsGet();
    if (wifiHasAnySsid(settings)) {
        displayShowStatus("WiFi connecting");
        uint32_t started = millis();
        while (!wifiIsConnected() && millis() - started < 12000) { wifiMaintain(); displayTick(); delay(20); }
    } else {
        displayShowStatus("Set WiFi in portal");
    }

    if (wifiIsConnected()) {
        configTime(0, 0, "pool.ntp.org", "time.nist.gov");
        setenv("TZ", "CST-8", 1);
        tzset();
        g_ntpStarted = true;
    }

    g_netMutex = xSemaphoreCreateMutex();
    g_networkStarted = millis();
    webServerStart(g_usageData);
    xTaskCreatePinnedToCore(networkTask, "dashboard-net", 12288, nullptr, 1, nullptr, 0);
    Serial.println("[Main] V3 dashboard started");
}

void loop() {
    uint32_t now = millis();
    wifiMaintain();
    if (!g_ntpStarted && wifiIsConnected()) {
        configTime(0, 0, "pool.ntp.org", "time.nist.gov");
        setenv("TZ", "CST-8", 1);
        tzset();
        g_ntpStarted = true;
    }

    static uint32_t seenGeneration = UINT32_MAX;
    static bool seenReachable = false;
    NetworkSnapshot snapshot;
    xSemaphoreTake(g_netMutex, portMAX_DELAY);
    snapshot = g_net;
    xSemaphoreGive(g_netMutex);

    Settings settings = settingsGet();
    bool settingsChanged = webServerConsumeSettingsChanged();
    bool proxyConfigured = settings.proxyUrl[0] != '\0';
    bool statusReachable = !proxyConfigured
        || (snapshot.lastStatusSuccess && now - snapshot.lastStatusSuccess <= 7000)
        || now - g_networkStarted <= 7000;
    if (snapshot.generation != seenGeneration || statusReachable != seenReachable || settingsChanged) {
        seenGeneration = snapshot.generation;
        seenReachable = statusReachable;
        g_usageData = snapshot.usage;
        DashboardStatus visibleStatus = proxyConfigured ? snapshot.status : DashboardStatus{};
        displayUpdate(snapshot.usage, visibleStatus, settings, statusReachable, proxyConfigured);
        webServerUpdateDashboard(snapshot.usage, visibleStatus, statusReachable, proxyConfigured);
    }

    updateButtons(now);
    webServerTick();
    displayTick();
    delay(5);
}
