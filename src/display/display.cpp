#include "display.h"
#include "mascot.h"
#include "../config/config.h"
#include <TFT_eSPI.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

static TFT_eSPI g_tft;
TFT_eSprite g_spr(&g_tft);
TFT_eSprite& spr = g_spr;

enum ManualView : uint8_t { VIEW_MAIN, VIEW_USAGE, VIEW_SLEEP };
enum Screen : uint8_t { SCR_IDLE, SCR_THINK, SCR_WORK, SCR_DONE, SCR_ERROR,
                        SCR_USAGE, SCR_OFFLINE, SCR_SLEEP };

static const uint32_t FRAME_MS = 33;
static const uint32_t DONE_MS = 8000;
static const uint32_t AUTO_SLEEP_MS = 10UL * 60UL * 1000UL;
static const int BL_CHANNEL = 0;

static bool g_ready = false;
static bool g_hasData = false;
static bool g_proxyConfigured = false;
static bool g_statusReachable = true;
static bool g_lastSleep = false;
static UsageData g_usage = {};
static DashboardStatus g_status = {};
static DashboardStatus g_errorStatus = {};
static Settings g_settings = {};
static ManualView g_view = VIEW_MAIN;
static Screen g_screen = SCR_IDLE;
static uint32_t g_screenAt = 0;
static uint32_t g_lastFrame = 0;
static uint32_t g_lastInteraction = 0;
static uint32_t g_doneRevision = 0;
static uint32_t g_doneAt = 0;
static uint32_t g_dismissedError = 0;
static uint8_t g_userBrightness = 100;
static char g_ack[32] = {};
static uint32_t g_ackUntil = 0;

static void applyBrightness(uint8_t pct) {
    if (pct > 100) pct = 100;
    ledcWrite(BL_CHANNEL, (uint32_t)pct * 255 / 100);
}

static void setFontSmall() { g_spr.setTextFont(2); }

static void text(const char* value, int x, int y, uint16_t color,
                 uint8_t datum = TL_DATUM, uint8_t font = 2) {
    g_spr.setTextDatum(datum);
    g_spr.setTextColor(color);
    g_spr.drawString(value ? value : "", x, y, font);
}

static void fitText(const char* value, char* out, size_t outLen, int maxWidth) {
    snprintf(out, outLen, "%s", value ? value : "");
    setFontSmall();
    if (g_spr.textWidth(out) <= maxWidth) return;
    size_t len = strlen(out);
    while (len > 3 && g_spr.textWidth(out) > maxWidth) out[--len] = '\0';
    if (len > 3) { out[len - 3] = '.'; out[len - 2] = '.'; out[len - 1] = '.'; }
}

static void formatDuration(uint32_t sec, char* out, size_t len) {
    if (sec >= 3600) snprintf(out, len, "%lu:%02lu:%02lu",
                              (unsigned long)(sec / 3600),
                              (unsigned long)((sec / 60) % 60),
                              (unsigned long)(sec % 60));
    else snprintf(out, len, "%lu:%02lu", (unsigned long)(sec / 60),
                  (unsigned long)(sec % 60));
}

static void formatTokenCount(uint32_t tokens, char* out, size_t len) {
    if (tokens < 1000) {
        snprintf(out, len, "%lu", (unsigned long)tokens);
    } else if (tokens < 1000000) {
        if (tokens % 1000 == 0) snprintf(out, len, "%luk", (unsigned long)(tokens / 1000));
        else snprintf(out, len, "%.1fk", tokens / 1000.0f);
    } else {
        snprintf(out, len, "%.1fm", tokens / 1000000.0f);
    }
}

static time_t parseIsoUtc(const char* iso) {
    if (!iso || !iso[0]) return 0;
    struct tm t = {};
    if (sscanf(iso, "%d-%d-%dT%d:%d:%d", &t.tm_year, &t.tm_mon, &t.tm_mday,
               &t.tm_hour, &t.tm_min, &t.tm_sec) < 5) return 0;
    t.tm_year -= 1900; t.tm_mon -= 1;
    int y = t.tm_year + 1900, m = t.tm_mon + 1, d = t.tm_mday;
    y -= (m <= 2);
    long era = (y >= 0 ? y : y - 399) / 400;
    unsigned yoe = (unsigned)(y - era * 400);
    unsigned doy = (153u * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
    unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    return (time_t)((era * 146097L + (long)doe - 719468L) * 86400L
                    + t.tm_hour * 3600L + t.tm_min * 60L + t.tm_sec);
}

static void resetCountdown(const char* iso, char* out, size_t len) {
    time_t now = time(nullptr), at = parseIsoUtc(iso);
    if (now < 1000000000L || !at) { snprintf(out, len, "--:--"); return; }
    uint32_t sec = at > now ? (uint32_t)(at - now) : 0;
    snprintf(out, len, "%lu:%02lu", (unsigned long)(sec / 3600),
             (unsigned long)((sec % 3600) / 60));
}

static uint16_t usageColor(uint8_t pct) {
    if (pct <= 30) return COL_GREEN;
    if (pct <= 60) return COL_AMBER;
    if (pct <= 80) return COL_ORANGE2;
    return COL_RED;
}

static void topBar(const char* suffix = nullptr) {
    g_spr.fillRect(0, 0, SCREEN_W, 18, 0x2104);
    char title[64];
    const DashboardStatus& header = g_screen == SCR_ERROR ? g_errorStatus : g_status;
    char fallback[16] = "CLAUDE";
    if (!header.project[0]) {
        time_t now = time(nullptr);
        if (now > 1000000000L) {
            struct tm local; localtime_r(&now, &local);
            strftime(fallback, sizeof(fallback), "%H:%M", &local);
        }
    }
    const char* project = header.project[0] ? header.project : fallback;
    if (suffix && suffix[0]) snprintf(title, sizeof(title), "%s   %s", project, suffix);
    else snprintf(title, sizeof(title), "%s", project);
    char fitted[48]; fitText(title, fitted, sizeof(fitted), 205);
    text(fitted, 6, 3, COL_MUTED);
    if (header.activeCount > 1) {
        char count[8]; snprintf(count, sizeof(count), "+%u", header.activeCount - 1);
        g_spr.fillRoundRect(218, 2, 28, 14, 7, COL_ORANGE);
        text(count, 232, 3, COL_BG, TC_DATUM);
    }
}

static void buttonTabs(const char* top, const char* bottom) {
    setFontSmall();
    if (top) {
        int w = g_spr.textWidth(top) + 14;
        g_spr.fillRect(320 - w, 0, w, 18, COL_TRACK);
        text(top, 313, 3, COL_TEXT, TR_DATUM);
    }
    if (bottom) {
        int w = g_spr.textWidth(bottom) + 14;
        g_spr.fillRect(320 - w, 152, w, 18, COL_TRACK);
        text(bottom, 313, 155, COL_TEXT, TR_DATUM);
    }
}

static void drawUsageBar(int x, int y, int w, uint8_t pct) {
    g_spr.fillRoundRect(x, y, w, 8, 4, COL_TRACK);
    int fill = w * min((int)pct, 100) / 100;
    if (fill > 0) g_spr.fillRoundRect(x, y, fill, 8, 4, usageColor(pct));
}

static void drawIdle(uint32_t t) {
    topBar(g_proxyConfigured ? "READY" : "NO LIVE STATUS");
    Pose p; uint32_t cycle = t % 6000;
    if ((cycle > 2000 && cycle < 2180) || (cycle > 5200 && cycle < 5380)) p.eyes = E_BLINK;
    if (cycle > 3000 && cycle < 3800) p.ex = -1;
    else if (cycle > 3800 && cycle < 4600) p.ex = 1;
    p.blush = true; drawGuy(28, 76, 3, p);
    const UsageBlock& u = g_usage.fiveHour.available ? g_usage.fiveHour : g_usage.sevenDay;
    if (g_settings.showUsagePct) {
        text(g_usage.fiveHour.available ? "5h usage" : "7d usage", 234, 36, COL_MUTED, TC_DATUM);
        char pct[10]; if (u.available) snprintf(pct, sizeof(pct), "%u%%", u.utilization); else snprintf(pct, sizeof(pct), "--");
        g_spr.setFreeFont(&FreeSansBold24pt7b); g_spr.setTextDatum(MC_DATUM);
        g_spr.setTextColor(u.available ? usageColor(u.utilization) : COL_MUTED); g_spr.drawString(pct, 234, 77);
    }
    setFontSmall();
    if (g_settings.showProgressBar && u.available) drawUsageBar(172, 112, 124, u.utilization);
    if (g_settings.showResetTime && u.resetsAt[0]) {
        char cd[16], line[28]; resetCountdown(u.resetsAt, cd, sizeof(cd));
        snprintf(line, sizeof(line), "reset in %s", cd); text(line, 234, 132, COL_MUTED, TC_DATUM);
    }
    if (g_usage.stale) text("STALE", 8, 152, COL_AMBER);
    buttonTabs("Usage", "Sleep");
}

static void drawThinking(uint32_t t) {
    topBar("THINKING"); Pose p; p.ex = 1; p.ey = -1; p.by = (t / 600) % 2;
    GuyFrame f = drawGuy(28, 78, 3, p); thought(f, 22, -16, t);
    text("Thinking...", 172, 26, COL_TEXT, TL_DATUM, 4);
    char elapsed[16]; formatDuration(g_status.elapsedSec, elapsed, sizeof(elapsed));
    text("Elapsed", 172, 66, COL_MUTED); text(elapsed, 308, 66, COL_TEXT, TR_DATUM);

    char tokens[20] = "--";
    if (g_status.metricsAvailable) {
        char value[16]; formatTokenCount(g_status.contextTokens, value, sizeof(value));
        snprintf(tokens, sizeof(tokens), "%s%s", g_status.metricsAgeSec > 300 ? "~" : "", value);
    }
    text("Tokens", 172, 92, COL_MUTED);
    text(tokens, 308, 92, g_status.metricsAgeSec > 300 ? COL_MUTED : COL_TEXT, TR_DATUM);

    char model[40]; fitText(g_status.model[0] ? g_status.model : "--", model, sizeof(model), 88);
    text("Model", 172, 118, COL_MUTED);
    text(model, 308, 118, g_status.model[0] ? COL_TEXT : COL_MUTED, TR_DATUM);
    buttonTabs("Usage", nullptr);
}

static void drawWorking(uint32_t t) {
    topBar("WORKING"); float phase = (t % 4200) / 4200.0f;
    float tri = phase < .5f ? phase * 2 : 2 - phase * 2; bool step = (t / 170) % 2;
    Pose p; p.legs = step ? L_W1 : L_W2; p.aL = step ? A_MID : A_SIDE;
    p.aR = step ? A_SIDE : A_MID; p.ex = phase < .5f ? 1 : -1;
    drawGuy(14 + 3 * lroundf(tri * 10), 78, 3, p);
    const char* tool = g_status.tool[0] ? g_status.tool : "Tool";
    int badgeW = min(g_spr.textWidth(tool) + 14, 136);
    g_spr.fillRoundRect(172, 30, badgeW, 20, 4, COL_ORANGE); text(tool, 172 + badgeW / 2, 33, COL_BG, TC_DATUM);
    char target[80]; fitText(g_status.target, target, sizeof(target), 136); text(target, 172, 60, COL_TEXT);
    if (g_status.tasksTotal) {
        char tasks[24]; snprintf(tasks, sizeof(tasks), "Tasks %u / %u", g_status.tasksDone, g_status.tasksTotal);
        text(tasks, 172, 92, COL_MUTED); drawUsageBar(172, 112, 136, (uint8_t)(100UL * g_status.tasksDone / g_status.tasksTotal));
    }
    char elapsed[16]; formatDuration(g_status.elapsedSec, elapsed, sizeof(elapsed));
    text(elapsed, 308, 132, COL_MUTED, TR_DATUM); buttonTabs("Usage", nullptr);
}

static void drawDone(uint32_t t) {
    topBar("DONE"); int dy = hop(t, 1000, 7); bool air = dy < -1;
    Pose p; p.eyes = E_HAPPY; p.blush = true; p.dy = dy; p.legs = air ? L_TUCK : L_STAND; p.aL = p.aR = A_UP;
    GuyFrame f = drawGuy(28, 78, 3, p); spark(f, -3, -6, t, 0); spark(f, 39, -4, t, 1); spark(f, 42, 10, t, 0);
    text("All done", 172, 42, COL_GREEN, TL_DATUM, 4);
    char elapsed[20]; formatDuration(g_status.elapsedSec, elapsed, sizeof(elapsed));
    text("Time", 172, 88, COL_MUTED); text(elapsed, 308, 88, COL_TEXT, TR_DATUM);
    if (g_status.tasksTotal) { char tasks[24]; snprintf(tasks, sizeof(tasks), "%u / %u tasks", g_status.tasksDone, g_status.tasksTotal); text(tasks, 308, 110, COL_MUTED, TR_DATUM); }
    buttonTabs("Usage", "OK");
}

static void drawError(uint32_t t) {
    topBar("STOPPED"); int shake = (t % 2200) < 450 ? ((t / 70) % 2 ? 3 : -3) : 0;
    Pose p; p.eyes = E_X; p.aL = p.aR = A_DOWN; p.by = 1;
    GuyFrame f = drawGuy(28 + shake, 78, 3, p); sweatDrop(f, 33, -3);
    text("Stopped", 172, 38, COL_RED, TL_DATUM, 4);
    char msg[96]; fitText(g_errorStatus.message[0] ? g_errorStatus.message : "Claude Code stopped", msg, sizeof(msg), 136);
    text(msg, 172, 82, COL_MUTED); buttonTabs("Dismiss", "Dismiss");
}

// Countdown for the USAGE cards: "2:15" under a day, "3d 4h" beyond.
static void cardCountdown(time_t now, time_t at, char* out, size_t len) {
    uint32_t sec = at > now ? (uint32_t)(at - now) : 0;
    if (sec >= 86400UL) snprintf(out, len, "%lud %luh", (unsigned long)(sec / 86400), (unsigned long)((sec % 86400) / 3600));
    else snprintf(out, len, "%lu:%02lu", (unsigned long)(sec / 3600), (unsigned long)((sec % 3600) / 60));
}

// One limit card (60 px tall): label + absolute reset time (Taipei) on top,
// big percentage + bar + countdown below.
static void usageCard(const char* label, const UsageBlock& block, int y) {
    text(label, 14, y, COL_MUTED);
    time_t now = time(nullptr), at = parseIsoUtc(block.resetsAt);
    bool clockOk = now > 1000000000L && at;
    if (g_settings.showResetTime && block.resetsAt[0]) {
        char when[24] = "resets --:--";
        if (clockOk) {
            struct tm local; localtime_r(&at, &local);
            strftime(when, sizeof(when), at - now >= 86400 ? "resets %m/%d %H:%M" : "resets %H:%M", &local);
        }
        text(when, 306, y, COL_MUTED, TR_DATUM);
    }
    char pct[8];
    if (block.available) snprintf(pct, sizeof(pct), "%u%%", block.utilization); else snprintf(pct, sizeof(pct), "--");
    text(pct, 14, y + 20, block.available ? usageColor(block.utilization) : COL_MUTED, TL_DATUM, 4);
    if (g_settings.showProgressBar && block.available) drawUsageBar(96, y + 29, 156, block.utilization);
    if (g_settings.showResetTime && block.resetsAt[0]) {
        char cd[16] = "--:--"; if (clockOk) cardCountdown(now, at, cd, sizeof(cd));
        text(cd, 306, y + 25, COL_TEXT, TR_DATUM);
    }
}

static void drawUsageDetail() {
    topBar("USAGE");
    usageCard("5 HOURS", g_usage.fiveHour, 26);
    if (g_settings.show7dPct) {
        g_spr.drawFastHLine(14, 87, 292, COL_TRACK);
        usageCard("7 DAYS", g_usage.sevenDay, 92);
    }
    uint16_t stateCol = g_usage.stale ? COL_AMBER : COL_GREEN;
    g_spr.fillCircle(18, 162, 3, stateCol);
    text(g_usage.stale ? "STALE" : "LIVE", 26, 155, stateCol);
    char updated[32]; snprintf(updated, sizeof(updated), "updated %s", g_usage.timestamp[0] ? g_usage.timestamp : "--:--:--");
    text(updated, 76, 155, COL_MUTED);
    buttonTabs("Back", "Sleep");
}

static void drawOffline(uint32_t t) {
    topBar("OFFLINE"); Pose p; p.eyes = E_CLOSED; p.aL = p.aR = A_DOWN; p.by = (t / 1500) % 2;
    GuyFrame f = drawGuy(28, 78, 3, p); zzz(f, 32, -6, t);
    text("Proxy offline", 172, 44, COL_AMBER, TL_DATUM, 4); text("Keeping last usage", 172, 84, COL_MUTED);
    if (g_usage.valid) { char pct[20]; snprintf(pct, sizeof(pct), "5h  %u%%", g_usage.fiveHour.utilization); text(pct, 172, 108, COL_TEXT); }
    buttonTabs("Usage", "Sleep");
}

static void drawSleep(uint32_t t) {
    Pose p; p.eyes = E_CLOSED; p.aL = p.aR = A_DOWN; p.by = (t / 1500) % 2; p.col = 0x6A06;
    GuyFrame f = drawGuy(28, 78, 3, p); zzz(f, 32, -6, t);
    char clockText[16] = "--:--"; time_t now = time(nullptr);
    if (now > 1000000000L) { struct tm local; localtime_r(&now, &local); strftime(clockText, sizeof(clockText), "%H:%M", &local); }
    text(clockText, 172, 34, COL_MUTED, TL_DATUM, 7); text("Nothing running", 172, 108, 0x4A48); buttonTabs(nullptr, "Wake");
}

static Screen pickScreen(uint32_t now) {
    bool active = g_status.state == DASH_THINKING || g_status.state == DASH_WORKING;
    bool error = g_errorStatus.revision && g_errorStatus.revision != g_dismissedError;
    if (g_proxyConfigured && !g_statusReachable) return SCR_OFFLINE;
    if (g_status.state == DASH_THINKING) return SCR_THINK;
    if (g_status.state == DASH_WORKING) return SCR_WORK;
    if (error) return SCR_ERROR;
    if (g_status.state == DASH_DONE && g_status.revision == g_doneRevision && now - g_doneAt < DONE_MS) return SCR_DONE;
    if (g_view == VIEW_USAGE) return SCR_USAGE;
    if (g_view == VIEW_SLEEP || (!active && now - g_lastInteraction >= AUTO_SLEEP_MS)) return SCR_SLEEP;
    return SCR_IDLE;
}

static void renderFrame(uint32_t now) {
    Screen next = pickScreen(now); if (next != g_screen) { g_screen = next; g_screenAt = now; }
    bool sleeping = next == SCR_SLEEP; if (sleeping != g_lastSleep) { applyBrightness(sleeping ? 5 : g_userBrightness); g_lastSleep = sleeping; }
    uint32_t t = now - g_screenAt; g_spr.fillSprite(COL_BG);
    switch (next) {
        case SCR_IDLE: drawIdle(t); break; case SCR_THINK: drawThinking(t); break;
        case SCR_WORK: drawWorking(t); break; case SCR_DONE: drawDone(t); break;
        case SCR_ERROR: drawError(t); break; case SCR_USAGE: drawUsageDetail(); break;
        case SCR_OFFLINE: drawOffline(t); break; case SCR_SLEEP: drawSleep(t); break;
    }
    if (g_ack[0] && (int32_t)(g_ackUntil - now) > 0) {
        int w = min(g_spr.textWidth(g_ack) + 28, 260); g_spr.fillRoundRect(160 - w / 2, 66, w, 34, 6, COL_ORANGE);
        text(g_ack, 160, 75, COL_BG, TC_DATUM, 4);
    }
    g_spr.pushSprite(0, 0);
}

bool displayInit() {
    pinMode(PIN_LCD_POWER, OUTPUT); digitalWrite(PIN_LCD_POWER, HIGH);
    g_tft.init(); g_tft.setRotation(1); g_tft.fillScreen(COL_BG);
    ledcSetup(BL_CHANNEL, 5000, 8); ledcAttachPin(PIN_LCD_BL, BL_CHANNEL); applyBrightness(g_userBrightness);
    g_spr.setColorDepth(16); if (!g_spr.createSprite(SCREEN_W, SCREEN_H)) return false;
    g_spr.setTextWrap(false); g_ready = true; g_lastInteraction = millis(); g_screenAt = millis(); return true;
}

void displaySetBrightness(uint8_t pct) { g_userBrightness = min((int)pct, 100); if (g_screen != SCR_SLEEP) applyBrightness(g_userBrightness); }
void displayShowStatus(const char* msg) { if (!g_ready) return; g_spr.fillSprite(COL_BG); text(msg, SCREEN_W / 2, SCREEN_H / 2, COL_MUTED, MC_DATUM, 4); g_spr.pushSprite(0, 0); }
void displayShowError(const char* msg) { if (!g_ready) return; g_spr.fillSprite(COL_BG); text("! ERROR", 10, 40, COL_RED, TL_DATUM, 4); text(msg, 10, 84, COL_TEXT); g_spr.pushSprite(0, 0); }

void displayUpdate(const UsageData& usage, const DashboardStatus& status,
                   const Settings& settings, bool statusReachable, bool proxyConfigured) {
    uint32_t now = millis(), oldRevision = g_status.revision;
    g_usage = usage; g_status = status; g_settings = settings; g_statusReachable = statusReachable;
    g_proxyConfigured = proxyConfigured; g_hasData = usage.valid;
    if (!proxyConfigured) {
        g_errorStatus = DashboardStatus{};
        g_dismissedError = 0;
    }
    if (status.revision != oldRevision) {
        if (status.state == DASH_DONE) { g_doneRevision = status.revision; g_doneAt = now; }
        if (status.state == DASH_ERROR) g_errorStatus = status;
        if (status.state == DASH_THINKING || status.state == DASH_WORKING || status.state == DASH_ERROR) { g_view = VIEW_MAIN; g_lastInteraction = now; }
    }
}

bool displayHasData() { return g_hasData; }
void displayShowStale() { g_usage.stale = true; }
void displayTopShort() { uint32_t now = millis(); g_lastInteraction = now; if (g_screen == SCR_ERROR) { g_dismissedError = g_errorStatus.revision; g_view = VIEW_MAIN; return; } if (g_screen == SCR_SLEEP) { g_view = VIEW_MAIN; return; } g_view = g_view == VIEW_USAGE ? VIEW_MAIN : VIEW_USAGE; }
void displayBottomShort() { uint32_t now = millis(); g_lastInteraction = now; if (g_screen == SCR_ERROR) { g_dismissedError = g_errorStatus.revision; g_view = VIEW_MAIN; return; } g_view = g_screen == SCR_SLEEP ? VIEW_MAIN : VIEW_SLEEP; }
void displayShowAck(const char* message) { snprintf(g_ack, sizeof(g_ack), "%s", message ? message : ""); g_ackUntil = millis() + 900; }
const char* displayScreenName() {
    switch (g_screen) {
        case SCR_THINK: return "thinking"; case SCR_WORK: return "working";
        case SCR_DONE: return "done"; case SCR_ERROR: return "error";
        case SCR_USAGE: return "usage"; case SCR_OFFLINE: return "offline";
        case SCR_SLEEP: return "sleep"; default: return "idle";
    }
}
void displayTick() { if (!g_ready) return; uint32_t now = millis(); if (now - g_lastFrame < FRAME_MS) return; g_lastFrame = now; renderFrame(now); }
