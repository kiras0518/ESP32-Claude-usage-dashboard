#include "api_service.h"
#include "../config/config.h"
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include "isrg_root_x1.h"
#include <string.h>
#include <Arduino.h>
#include <time.h>

// Wall-clock time of the last successful fetch, in the device's local zone
// (TZ=CST-8 is set in main.cpp, so this is Taipei time, UTC+8).
static void stampFetchTime(char* out, size_t len) {
    time_t now = time(nullptr);
    if (now < 1000000000L) { snprintf(out, len, "--:--:--"); return; }  // NTP not synced yet
    struct tm local;
    localtime_r(&now, &local);
    strftime(out, len, "%H:%M:%S", &local);
}

// If the stored value already looks like a full cookie string (contains '=' or ';'),
// send it as-is. Otherwise assume it's just the sessionKey value and prepend the name.
static void buildCookieHeader(const char* sessionKey, char* buf, size_t len) {
    if (strchr(sessionKey, '=') || strchr(sessionKey, ';'))
        snprintf(buf, len, "%s", sessionKey);
    else
        snprintf(buf, len, "sessionKey=%s", sessionKey);
}

static bool doGet(const char* url, const char* cookieHeader,
                  String& responseBody) {
    WiFiClientSecure client;
    client.setInsecure();  // skip TLS cert check — personal device only

    HTTPClient http;
    if (!http.begin(client, url)) {
        Serial.printf("[API] begin failed: %s\n", url);
        return false;
    }
    http.setTimeout(10000);
    http.addHeader("Accept", "application/json");
    http.addHeader("Cookie", cookieHeader);
    http.addHeader("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36");
    http.addHeader("Referer", "https://claude.ai/");
    http.addHeader("Origin", "https://claude.ai");

    int code = http.GET();
    if (code == 200) {
        responseBody = http.getString();
        http.end();
        return true;
    }
    Serial.printf("[API] HTTP %d for %s\n", code, url);
    if (code < 0) Serial.printf("[API] error: %s\n", http.errorToString(code).c_str());
    http.end();
    return false;
}

// Discover org UUID from /api/organizations — find org with "chat" capability.
static bool fetchOrgId(const char* cookieHeader, char* orgIdBuf, size_t orgIdLen) {
    String body;
    if (!doGet(CLAUDE_ORG_URL, cookieHeader, body)) return false;

    JsonDocument doc;
    if (deserializeJson(doc, body)) return false;

    JsonArray orgs = doc.as<JsonArray>();
    if (orgs.isNull() || orgs.size() == 0) return false;

    const char* found = nullptr;
    for (JsonObject org : orgs) {
        for (JsonVariant cap : org["capabilities"].as<JsonArray>()) {
            if (strcmp(cap.as<const char*>() ?: "", "chat") == 0) {
                found = org["uuid"];
                break;
            }
        }
        if (found) break;
    }
    if (!found) found = orgs[0]["uuid"];
    if (!found) return false;

    snprintf(orgIdBuf, orgIdLen, "%s", found);
    Serial.printf("[API] org: %s\n", orgIdBuf);
    return true;
}

static void parseBlock(JsonObject obj, UsageBlock& block) {
    block.available = !obj.isNull();
    if (!block.available) { block.utilization = 0; block.resetsAt[0] = '\0'; return; }

    // API returns utilization as a 0.0–1.0 fraction (e.g. 0.20 = 20%)
    float f = 0.0f;
    if (!obj["utilization"].isNull())          f = obj["utilization"].as<float>();
    else if (!obj["utilization_pct"].isNull()) f = obj["utilization_pct"].as<float>();
    block.utilization = (uint8_t)min((int)lroundf(f), 100);

    const char* rst = nullptr;
    if (!obj["resets_at"].isNull())  rst = obj["resets_at"].as<const char*>();
    else if (!obj["reset_at"].isNull()) rst = obj["reset_at"].as<const char*>();
    snprintf(block.resetsAt, sizeof(block.resetsAt), "%s", rst ? rst : "");
}

bool apiFetch(UsageData& out, const char* sessionKey, char* orgId, size_t orgIdLen) {
    out.valid = false;
    out.stale = false;
    out.activity = ACT_UNKNOWN;   // claude.ai has no activity signal

    if (!sessionKey || !sessionKey[0]) {
        Serial.println("[API] no session key");
        return false;
    }

    char cookie[544];
    buildCookieHeader(sessionKey, cookie, sizeof(cookie));

    if (!orgId[0]) {
        if (!fetchOrgId(cookie, orgId, orgIdLen)) {
            Serial.println("[API] org discovery failed");
            return false;
        }
    }

    char url[160];
    snprintf(url, sizeof(url), CLAUDE_USAGE_FMT, orgId);

    String body;
    if (!doGet(url, cookie, body)) {
        // 401/403 → stale org ID, force re-discovery next time
        orgId[0] = '\0';
        return false;
    }

    JsonDocument doc;
    if (deserializeJson(doc, body)) {
        Serial.println("[API] usage JSON parse error");
        return false;
    }

    parseBlock(doc["five_hour"].as<JsonObject>(), out.fiveHour);
    parseBlock(doc["seven_day"].as<JsonObject>(), out.sevenDay);
    parseBlock(doc["seven_day_opus"].as<JsonObject>(), out.sevenDayOpus);

    // Current model: the model-scoped limit carries its display name
    out.model[0] = '\0';
    for (JsonObject lim : doc["limits"].as<JsonArray>()) {
        const char* name = lim["scope"]["model"]["display_name"];
        if (name && name[0]) {
            snprintf(out.model, sizeof(out.model), "%s", name);
            break;
        }
    }

    stampFetchTime(out.timestamp, sizeof(out.timestamp));

    out.valid = true;
    return true;
}

// ── Proxy mode ───────────────────────────────────────────────────────
// The proxy already returns our exact schema, so parsing is trivial and
// no session cookie or org discovery is needed.

static void parseProxyBlock(JsonObject obj, UsageBlock& block) {
    if (obj.isNull()) { block.available = false; block.utilization = 0; block.resetsAt[0] = '\0'; return; }
    block.available   = obj["available"] | false;
    block.utilization = (uint8_t)min((int)(obj["utilization"] | 0), 100);
    snprintf(block.resetsAt, sizeof(block.resetsAt), "%s",
             (const char*)(obj["resetsAt"] | ""));
}

bool apiFetchProxy(UsageData& out, const char* url, const char* token, bool force) {
    out.valid = false;
    out.stale = false;
    if (!url || !url[0]) return false;

    // Append ?force=1 (or &force=1) so the proxy bypasses its cache and fetches
    // fresh from Anthropic — used for the manual (button) refresh only.
    char reqUrl[200];
    if (force) {
        snprintf(reqUrl, sizeof(reqUrl), "%s%sforce=1", url, strchr(url, '?') ? "&" : "?");
        url = reqUrl;
    }

    bool https = strncmp(url, "https://", 8) == 0;

    WiFiClientSecure tlsClient;
    WiFiClient       plainClient;
    HTTPClient http;
    bool ok;
    if (https) {
        tlsClient.setCACert(ISRG_ROOT_X1);   // verifies e.g. *.ts.net (Let's Encrypt)
        ok = http.begin(tlsClient, url);
    } else {
        ok = http.begin(plainClient, url);
    }
    if (!ok) {
        Serial.printf("[Proxy] begin failed: %s\n", url);
        return false;
    }
    http.setTimeout(10000);
    http.addHeader("Accept", "application/json");
    if (token && token[0]) {
        char auth[112];
        snprintf(auth, sizeof(auth), "Bearer %s", token);
        http.addHeader("Authorization", auth);
    }

    int code = http.GET();
    if (code != 200) {
        Serial.printf("[Proxy] HTTP %d for %s\n", code, url);
        if (code < 0) Serial.printf("[Proxy] error: %s\n", http.errorToString(code).c_str());
        http.end();
        return false;
    }
    String body = http.getString();
    http.end();

    JsonDocument doc;
    if (deserializeJson(doc, body)) {
        Serial.println("[Proxy] JSON parse error");
        return false;
    }
    if (!(doc["valid"] | false)) {
        Serial.printf("[Proxy] upstream error: %s\n", (const char*)(doc["error"] | "unknown"));
        return false;
    }

    parseProxyBlock(doc["fiveHour"].as<JsonObject>(),     out.fiveHour);
    parseProxyBlock(doc["sevenDay"].as<JsonObject>(),     out.sevenDay);
    parseProxyBlock(doc["sevenDayOpus"].as<JsonObject>(), out.sevenDayOpus);
    snprintf(out.model, sizeof(out.model), "%s", (const char*)(doc["model"] | ""));
    out.nextRefreshSec = (uint16_t)min((long)(doc["nextRefreshSec"] | 0), 65535L);

    // "activity" comes from Claude Code hooks → proxy; absent on older proxies.
    const char* act = doc["activity"] | "";
    out.activity = strcmp(act, "running") == 0 ? ACT_RUNNING
                 : strcmp(act, "idle")    == 0 ? ACT_IDLE
                 :                               ACT_UNKNOWN;

    out.stale = doc["stale"] | false;
    if (out.stale) Serial.println("[Proxy] serving stale cache");

    stampFetchTime(out.timestamp, sizeof(out.timestamp));
    out.valid = true;
    return true;
}

static bool makeStatusUrl(const char* usageUrl, char* out, size_t outLen) {
    if (!usageUrl || !usageUrl[0] || outLen < 16) return false;
    snprintf(out, outLen, "%s", usageUrl);
    char* query = strchr(out, '?');
    if (query) *query = '\0';
    char* scheme = strstr(out, "://");
    char* host = scheme ? scheme + 3 : out;
    char* path = strchr(host, '/');
    if (!path) {
        size_t used = strlen(out);
        if (used + 7 >= outLen) return false;
        snprintf(out + used, outLen - used, "/status");
        return true;
    }
    char* lastSlash = strrchr(path, '/');
    size_t prefix = (size_t)(lastSlash - out + 1);
    if (prefix + 6 >= outLen) return false;
    snprintf(out + prefix, outLen - prefix, "status");
    return true;
}

bool apiFetchProxyStatus(DashboardStatus& out, const char* usageUrl, const char* token) {
    char url[200];
    if (!makeStatusUrl(usageUrl, url, sizeof(url))) return false;

    const bool https = strncmp(url, "https://", 8) == 0;
    WiFiClientSecure tlsClient;
    WiFiClient plainClient;
    HTTPClient http;
    bool ok;
    if (https) {
        tlsClient.setCACert(ISRG_ROOT_X1);
        ok = http.begin(tlsClient, url);
    } else {
        ok = http.begin(plainClient, url);
    }
    if (!ok) return false;
    http.setTimeout(1500);
    http.addHeader("Accept", "application/json");
    if (token && token[0]) {
        char auth[112];
        snprintf(auth, sizeof(auth), "Bearer %s", token);
        http.addHeader("Authorization", auth);
    }
    int code = http.GET();
    if (code != 200) { http.end(); return false; }
    String body = http.getString();
    http.end();

    JsonDocument doc;
    if (deserializeJson(doc, body)) return false;
    const char* state = doc["state"] | "idle";
    out.state = strcmp(state, "thinking") == 0 ? DASH_THINKING
              : strcmp(state, "working") == 0 ? DASH_WORKING
              : strcmp(state, "done") == 0 ? DASH_DONE
              : strcmp(state, "error") == 0 ? DASH_ERROR
              : DASH_IDLE;
    out.revision = doc["revision"] | 0;
    out.elapsedSec = doc["elapsedSec"] | 0;
    out.updatedAgoSec = doc["updatedAgoSec"] | 0;
    out.contextTokens = doc["contextTokens"] | 0;
    out.contextWindow = doc["contextWindow"] | 0;
    out.metricsAgeSec = doc["metricsAgeSec"] | 0;
    out.activeCount = (uint8_t)min((int)(doc["activeCount"] | 0), 255);
    out.contextPct = (uint8_t)min((int)(doc["contextPct"] | 0), 100);
    out.metricsAvailable = doc["metricsAvailable"] | false;
    out.tasksDone = (uint16_t)min((long)(doc["tasks"]["done"] | 0), 65535L);
    out.tasksTotal = (uint16_t)min((long)(doc["tasks"]["total"] | 0), 65535L);
    snprintf(out.project, sizeof(out.project), "%s", (const char*)(doc["project"] | ""));
    snprintf(out.model, sizeof(out.model), "%s", (const char*)(doc["model"] | ""));
    snprintf(out.tool, sizeof(out.tool), "%s", (const char*)(doc["tool"] | ""));
    snprintf(out.target, sizeof(out.target), "%s", (const char*)(doc["target"] | ""));
    snprintf(out.message, sizeof(out.message), "%s", (const char*)(doc["message"] | ""));
    return true;
}
