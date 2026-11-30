#include "web_server.h"
#include "../storage/settings.h"
#include "../models/usage_data.h"
#include "../models/dashboard_status.h"
#include "../display/display.h"
#include <ESPAsyncWebServer.h>
#include <ArduinoJson.h>
#include <Arduino.h>
#include <WiFi.h>
#include <string.h>

static AsyncWebServer g_server(80);
static UsageData      g_usage = {};
static DashboardStatus g_dashboard = {};
static bool g_statusReachable = true;
static bool g_proxyConfigured = false;
static bool g_settingsChanged = false;
static portMUX_TYPE g_dashboardMux = portMUX_INITIALIZER_UNLOCKED;

static constexpr size_t SETTINGS_BODY_MAX = 2200;
static volatile bool g_restartRequested = false;
static volatile uint32_t g_restartRequestedAt = 0;

struct SettingsPostBody {
    size_t length;
    bool rejected;
    char data[SETTINGS_BODY_MAX + 1];
};

static const char HTML_PAGE[] PROGMEM = R"rawhtml(<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Claude Dashboard</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:sans-serif;background:#1c1917;color:#e7e5e4;padding:16px;min-height:100vh}
h1{color:#d97757;font-size:1.3rem;margin-bottom:16px;letter-spacing:.03em}
h2{font-size:.78rem;text-transform:uppercase;letter-spacing:.12em;color:#a8a29e;margin-bottom:10px}
.card{background:#292524;border:1px solid #44403c;border-radius:10px;padding:16px;margin-bottom:14px}
label.toggle{display:flex;align-items:center;gap:10px;margin:6px 0;font-size:.9rem;cursor:pointer}
label.toggle input{width:16px;height:16px;accent-color:#d97757;cursor:pointer}
.field{margin:10px 0}
.field>span{display:block;font-size:.8rem;color:#a8a29e;margin-bottom:4px}
.field .hint{font-size:.72rem;color:#78716c;margin-top:3px}
input[type=text],input[type=password],input[type=number]{
  width:100%;background:#1c1917;color:#e7e5e4;border:1px solid #57534e;
  border-radius:6px;padding:7px 10px;font-size:.9rem}
input:focus{outline:none;border-color:#d97757}
.readonly{opacity:.45;pointer-events:none}
.btn-row{display:flex;gap:10px;margin-top:14px;flex-wrap:wrap}
button{border:none;border-radius:6px;padding:8px 18px;cursor:pointer;font-size:.88rem;font-weight:600;transition:background .15s}
.btn-save{background:#d97757;color:#fff}.btn-save:hover{background:#c2603a}
.btn-reset{background:#44403c;color:#d6d3d1}.btn-reset:hover{background:#57534e}
.btn-refresh{background:#1a3d2b;color:#86efac}.btn-refresh:hover{background:#166534}
.btn-restart{display:none;background:#78350f;color:#fde68a}.btn-restart:hover{background:#92400e}
#status{font-size:.8rem;margin-top:8px;min-height:1.2em;transition:color .2s}
#oled-wrap{text-align:center;padding:8px 0}
canvas{border:2px solid #44403c;border-radius:6px;display:block;margin:0 auto;image-rendering:pixelated;max-width:100%;height:auto}
.meta{font-size:.75rem;color:#78716c;margin-top:6px;text-align:center}
</style>
</head>
<body>
<h1>Claude Usage Dashboard</h1>

<div class="card">
  <h2>Live Preview</h2>
  <div id="oled-wrap">
    <canvas id="oled" width="640" height="340"></canvas>
    <div class="meta" id="ts">No data yet</div>
  </div>
</div>

<div class="card">
  <h2>Display Settings</h2>
  <label class="toggle"><input type="checkbox" id="showUsagePct"> Primary % (5h or 7d)</label>
  <label class="toggle"><input type="checkbox" id="showProgressBar"> Progress Bar</label>
  <label class="toggle"><input type="checkbox" id="show7dPct"> 7-day %</label>
  <label class="toggle"><input type="checkbox" id="showResetTime"> Reset Time</label>
</div>

<div class="card">
  <h2>Connection Settings</h2>

  <div class="field">
    <span>WiFi Networks (up to 4)</span>
    <div class="hint">The device connects to whichever configured network is in range — add home, office, etc. It auto-switches when you move.</div>
  </div>
  <div id="wifiList"></div>

  <div class="field">
    <span>Usage Proxy URL (recommended)</span>
    <input type="text" id="proxyUrl" placeholder="http://192.168.x.x:8787/usage or https://node.tailnet.ts.net/usage">
    <div class="hint">If set, the device polls your local/Tailscale proxy instead of claude.ai — no cookie needed. See proxy/README.md.</div>
  </div>

  <div class="field">
    <span>Proxy Bearer Token</span>
    <input type="password" id="proxyToken" placeholder="Leave blank to keep current / none">
  </div>

  <div class="field">
    <span>Claude Cookie Header (legacy mode)</span>
    <input type="password" id="sessionKey" placeholder="Paste full Cookie header value">
    <div class="hint">Chrome DevTools → Network → any claude.ai request → Request Headers → <b>Cookie</b> → copy full value</div>
  </div>

  <div class="field">
    <span>Org ID (auto-discovered)</span>
    <input type="text" id="orgIdDisplay" class="readonly" readonly>
  </div>

  <div class="field">
    <span>Refresh Interval (ms)</span>
    <input type="number" id="refreshMs" min="5000" step="1000">
  </div>

  <div class="field">
    <span>AP Password (min 8 chars)</span>
    <input type="password" id="apPassword" placeholder="Leave blank to keep current">
  </div>

  <div class="btn-row">
    <button class="btn-save" onclick="saveSettings()">Save Settings</button>
    <button class="btn-refresh" onclick="refreshNow()">Refresh Data</button>
    <button class="btn-restart" id="restartButton" onclick="restartDevice()">Restart Device</button>
    <button class="btn-reset" onclick="resetSettings()">Reset Defaults</button>
  </div>
  <div id="status"></div>
</div>

<script>
const S = 2, W = 320, H = 170;
let cfg = {}, live = {};

function setStatus(msg, ok) {
  const el = document.getElementById('status');
  el.style.color = ok === false ? '#f87171' : '#34d399';
  el.textContent = msg;
  if (ok !== false) setTimeout(() => { el.textContent = ''; }, 3000);
}

function setRestartRequired(required) {
  document.getElementById('restartButton').style.display = required ? 'inline-block' : 'none';
}

async function loadSettings() {
  try {
    const r = await fetch('/api/settings');
    cfg = await r.json();
    document.getElementById('showUsagePct').checked   = !!cfg.showUsagePct;
    document.getElementById('showProgressBar').checked = !!cfg.showProgressBar;
    document.getElementById('show7dPct').checked      = !!cfg.show7dPct;
    document.getElementById('showResetTime').checked  = !!cfg.showResetTime;
    const wifi = cfg.wifi || [];
    const list = document.getElementById('wifiList');
    list.innerHTML = '';
    for (let i = 0; i < 4; i++) {
      list.insertAdjacentHTML('beforeend',
        '<div class="field"><span>WiFi ' + (i+1) + '</span>' +
        '<input type="text" id="wifiSsid' + i + '" placeholder="Network name (blank = unused)">' +
        '<input type="password" id="wifiPass' + i + '" placeholder="Password (blank = keep current)" style="margin-top:6px">' +
        '</div>');
      document.getElementById('wifiSsid' + i).value = (wifi[i] && wifi[i].ssid) || '';
    }
    document.getElementById('proxyUrl').value    = cfg.proxyUrl   || '';
    document.getElementById('proxyToken').value  = '';
    document.getElementById('refreshMs').value   = cfg.refreshMs  || 30000;
    document.getElementById('apPassword').value  = '';
    document.getElementById('sessionKey').value  = '';
    document.getElementById('orgIdDisplay').value = cfg.orgId || '(not yet discovered)';
  } catch(e) { setStatus('Failed to load settings', false); }
}

async function loadStatus() {
  try {
    const r = await fetch('/api/status');
    live = await r.json();
    const fh = (live.fiveHour || {});
    let label = live.valid
      ? (fh.available ? '5h: ' + (fh.utilization||0) + '%' : '') +
        ' — ' + (live.timestamp || '')
      : 'Waiting for data…';
    document.getElementById('ts').textContent = label.trim();
    drawPreview();
  } catch(e) {}
}

async function saveSettings() {
  const body = {
    showUsagePct:    document.getElementById('showUsagePct').checked,
    showProgressBar: document.getElementById('showProgressBar').checked,
    show7dPct:       document.getElementById('show7dPct').checked,
    showResetTime:   document.getElementById('showResetTime').checked,
    proxyUrl:        document.getElementById('proxyUrl').value.trim(),
    refreshMs:       parseInt(document.getElementById('refreshMs').value) || 30000,
  };
  body.wifi = [];
  for (let i = 0; i < 4; i++) {
    const slot = { ssid: document.getElementById('wifiSsid' + i).value.trim() };
    const pw = document.getElementById('wifiPass' + i).value;
    if (pw) slot.password = pw;
    body.wifi.push(slot);
  }
  const sk = document.getElementById('sessionKey').value.trim();
  const ap = document.getElementById('apPassword').value;
  const pt = document.getElementById('proxyToken').value.trim();
  if (sk) body.sessionKey   = sk;
  if (ap) body.apPassword   = ap;
  if (pt) body.proxyToken   = pt;

  try {
    const r = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    });
    if (r.ok) {
      const result = await r.json();
      cfg = Object.assign(cfg, body);
      setRestartRequired(!!result.restartRequired);
      setStatus(result.restartRequired
        ? 'Saved. Restart required for WiFi or AP changes.'
        : 'Saved and applied.');
      drawPreview();
    } else setStatus('Save failed', false);
  } catch(e) { setStatus('Save failed', false); }
}

async function resetSettings() {
  if (!confirm('Reset all settings to defaults?')) return;
  try {
    const r = await fetch('/api/reset', { method: 'POST' });
    if (r.ok) {
      const result = await r.json();
      setRestartRequired(!!result.restartRequired);
      setStatus('Defaults restored. Restart required.');
      await loadSettings();
    }
    else setStatus('Reset failed', false);
  } catch(e) { setStatus('Reset failed', false); }
}

async function refreshNow() {
  try {
    await fetch('/api/refresh', { method: 'POST' });
    setTimeout(loadStatus, 2000);
  } catch(e) {}
}

async function restartDevice() {
  if (!confirm('Restart the device now? The AP connection will disconnect briefly.')) return;
  try {
    const r = await fetch('/api/restart', { method: 'POST' });
    if (r.ok) setStatus('Restarting device…');
    else setStatus('Restart failed', false);
  } catch(e) { setStatus('Device is restarting…'); }
}

function drawPreview() {
  const canvas = document.getElementById('oled');
  const ctx = canvas.getContext('2d');
  const ORANGE = '#d97757', MUTED = '#a8a29e', TEXT = '#fff', GREEN = '#34d399';
  ctx.fillStyle = '#000';
  ctx.fillRect(0, 0, W * S, H * S);
  const d = live.dashboard || {}, screen = d.screen || 'idle';
  const fh = live.fiveHour || {}, sd = live.sevenDay || {};
  const options = {
    showUsagePct: document.getElementById('showUsagePct').checked,
    showProgressBar: document.getElementById('showProgressBar').checked,
    show7dPct: document.getElementById('show7dPct').checked,
    showResetTime: document.getElementById('showResetTime').checked,
  };
  const font = (n, bold=false) => ctx.font = (bold ? 'bold ' : '') + (n*S) + 'px monospace';
  const label = (v,x,y,c=TEXT,n=12,b=false) => { ctx.fillStyle=c; font(n,b); ctx.fillText(v || '',x*S,y*S); };
  const bar = (x,y,w,p) => { ctx.fillStyle='#292524';ctx.fillRect(x*S,y*S,w*S,7*S);ctx.fillStyle=p>80?'#f87171':p>60?'#fbbf24':GREEN;ctx.fillRect(x*S,y*S,Math.round(w*Math.min(p||0,100)/100)*S,7*S); };
  const resetAt = block => {
    if (!block || !block.resetsAt) return NaN;
    let at = new Date(block.resetsAt).getTime();
    if (!Number.isFinite(at)) {
      const m = block.resetsAt.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})/);
      if (m) at = Date.UTC(+m[1], +m[2]-1, +m[3], +m[4], +m[5], +m[6]);
    }
    return at;
  };
  const reset = block => {
    if (!block || !block.resetsAt) return '';
    const at = resetAt(block);
    if (!Number.isFinite(at)) return '--:--';
    const minutes = Math.max(0, Math.floor((at - Date.now()) / 60000));
    return Math.floor(minutes / 60) + ':' + String(minutes % 60).padStart(2,'0');
  };
  const mascot = (mood='normal') => {
    ctx.fillStyle=ORANGE;ctx.beginPath();ctx.roundRect(32*S,54*S,103*S,83*S,22*S);ctx.fill();
    ctx.strokeStyle='#1c1917';ctx.lineWidth=4*S;
    if(mood==='error'){ctx.beginPath();ctx.moveTo(57*S,76*S);ctx.lineTo(70*S,89*S);ctx.moveTo(70*S,76*S);ctx.lineTo(57*S,89*S);ctx.moveTo(96*S,76*S);ctx.lineTo(109*S,89*S);ctx.moveTo(109*S,76*S);ctx.lineTo(96*S,89*S);ctx.stroke();}
    else {ctx.beginPath();ctx.moveTo(58*S,82*S);ctx.lineTo(70*S,82*S);ctx.moveTo(96*S,82*S);ctx.lineTo(108*S,82*S);ctx.stroke();}
    if(mood==='sleep')label('Z z',120,55,MUTED,13,true);
  };
  const title = (suffix) => {ctx.fillStyle='#292524';ctx.fillRect(0,0,W*S,18*S);label((d.project||'CLAUDE')+'   '+suffix,6,13,MUTED,10,true);if((d.activeCount||0)>1)label('+'+(d.activeCount-1),275,13,ORANGE,10,true);};
  const elapsed = () => {const s=d.elapsedSec||0;return Math.floor(s/60)+':'+String(s%60).padStart(2,'0');};
  const tokens = value => {if(value<1000)return String(value);if(value<1000000)return value%1000===0?(value/1000)+'k':(value/1000).toFixed(1)+'k';return (value/1000000).toFixed(1)+'m';};

  if(screen==='usage') {
    title('USAGE');
    const card = (name,b,y) => {
      const at = resetAt(b), now = Date.now();
      label(name,14,y+13,MUTED,11,true);
      if(options.showResetTime&&b.resetsAt){
        const tz={timeZone:'Asia/Taipei',hourCycle:'h23',hour:'2-digit',minute:'2-digit'};
        if(Number.isFinite(at)&&at-now>=86400000)Object.assign(tz,{month:'2-digit',day:'2-digit'});
        const when=Number.isFinite(at)?new Date(at).toLocaleString('en-US',tz).replace(',',''):'--:--';
        ctx.textAlign='right';label('resets '+when,306,y+13,MUTED,10);
        const sec=Math.max(0,Math.floor((at-now)/1000));
        const cd=!Number.isFinite(at)?'--:--':sec>=86400?Math.floor(sec/86400)+'d '+Math.floor(sec%86400/3600)+'h':Math.floor(sec/3600)+':'+String(Math.floor(sec%3600/60)).padStart(2,'0');
        label(cd,306,y+38,TEXT,11);ctx.textAlign='left';
      }
      const p=b.available?(b.utilization||0):0;
      label(b.available?p+'%':'--',14,y+42,b.available?(p>80?'#f87171':p>60?'#fbbf24':GREEN):MUTED,20,true);
      if(options.showProgressBar&&b.available)bar(96,y+29,156,p);
    };
    card('5 HOURS',fh,26);
    if(options.show7dPct){ctx.fillStyle='#26303a';ctx.fillRect(14*S,87*S,292*S,1*S);card('7 DAYS',sd,92);}
    const sc=live.stale?'#fbbf24':GREEN;ctx.fillStyle=sc;ctx.beginPath();ctx.arc(18*S,162*S,3*S,0,7);ctx.fill();
    label(live.stale?'STALE':'LIVE',26,166,sc,10,true);label('updated '+(live.timestamp||'--:--:--'),76,166,MUTED,10);return;
  }
  if(screen==='sleep'){mascot('sleep');label(new Date().toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'}),172,82,MUTED,32,true);label('Nothing running',172,116,'#57534e',11);return;}
  title(screen.toUpperCase()); mascot(screen==='error'?'error':screen==='offline'?'sleep':'normal');
  if(screen==='idle') {const u=fh.available?fh:sd,p=u.available?(u.utilization||0):0;if(options.showUsagePct){label(fh.available?'5h usage':'7d usage',184,48,MUTED,11);label(u.available?p+'%':'--',184,92,p>80?'#f87171':GREEN,30,true);}if(options.showProgressBar&&u.available)bar(184,111,112,p);if(options.showResetTime&&u.resetsAt)label('reset in '+reset(u),184,138,MUTED,10);if(live.stale)label('STALE',8,160,'#fbbf24',10,true);}
  if(screen==='thinking'){const stale=(d.metricsAgeSec||0)>300;label('Thinking...',172,47,TEXT,20,true);label('Elapsed',172,78,MUTED,11);label(elapsed(),264,78,TEXT,11);label('Tokens',172,104,MUTED,11);label(d.metricsAvailable?(stale?'~':'')+tokens(d.contextTokens||0):'--',264,104,stale?MUTED:TEXT,11);label('Model',172,130,MUTED,11);label((d.model||'--').slice(0,14),230,130,d.model?TEXT:MUTED,10);}
  if(screen==='working'){label(d.tool||'Tool',172,48,ORANGE,15,true);label((d.target||'').slice(0,20),172,76,TEXT,10);if(d.tasksTotal)label('Tasks '+d.tasksDone+' / '+d.tasksTotal,172,105,MUTED,11);label(elapsed(),264,140,MUTED,10);}
  if(screen==='done'){label('All done',172,61,GREEN,21,true);label('Time  '+elapsed(),172,98,MUTED,11);}
  if(screen==='error'){label('Stopped',172,58,'#f87171',20,true);label((d.message||'Claude Code stopped').slice(0,20),172,93,MUTED,10);}
  if(screen==='offline'){label('Proxy offline',172,62,'#fbbf24',18,true);label('Keeping last usage',172,96,MUTED,10);}
}

document.querySelectorAll('input[type=checkbox]').forEach(el => {
  el.addEventListener('change', drawPreview);
});

loadSettings().then(drawPreview);
loadStatus();
setInterval(loadStatus, 1000);
</script>
</body>
</html>
)rawhtml";

// ── Route handlers ──────────────────────────────────────────────────

static bool isApRequest(AsyncWebServerRequest* req) {
    return req && req->client() && req->client()->localIP() == WiFi.softAPIP();
}

static bool requireApRequest(AsyncWebServerRequest* req) {
    if (isApRequest(req)) return true;
    req->send(403, "application/json",
              "{\"error\":\"configuration portal is only available at 192.168.4.1\"}");
    return false;
}

static void handleRoot(AsyncWebServerRequest* req) {
    if (!requireApRequest(req)) return;
    AsyncWebServerResponse* response = req->beginResponse(200, "text/html", HTML_PAGE);
    response->addHeader("Cache-Control", "no-store");
    req->send(response);
}

static void handleGetSettings(AsyncWebServerRequest* req) {
    if (!requireApRequest(req)) return;
    const Settings s = settingsGet();
    JsonDocument doc;
    doc["sessionKey"]      = "";            // never echoed
    doc["orgId"]           = s.orgId;
    doc["proxyUrl"]        = s.proxyUrl;
    doc["proxyToken"]      = "";            // never echoed
    JsonArray wifi = doc["wifi"].to<JsonArray>();
    for (int i = 0; i < WIFI_SLOTS; i++) {
        JsonObject o = wifi.add<JsonObject>();
        o["ssid"] = wifiSsidAt(s, i);       // passwords never echoed
    }
    doc["apPassword"]      = "";            // never echoed
    doc["refreshMs"]       = s.refreshMs;
    doc["showUsagePct"]    = s.showUsagePct;
    doc["showProgressBar"] = s.showProgressBar;
    doc["show7dPct"]       = s.show7dPct;
    doc["showResetTime"]   = s.showResetTime;

    String out;
    serializeJson(doc, out);
    AsyncWebServerResponse* response = req->beginResponse(200, "application/json", out);
    response->addHeader("Cache-Control", "no-store");
    req->send(response);
}

static void handleGetStatus(AsyncWebServerRequest* req) {
    if (!requireApRequest(req)) return;

    UsageData usage;
    DashboardStatus dashboard;
    bool reachable, proxyConfigured;
    portENTER_CRITICAL(&g_dashboardMux);
    usage = g_usage;
    dashboard = g_dashboard;
    reachable = g_statusReachable;
    proxyConfigured = g_proxyConfigured;
    portEXIT_CRITICAL(&g_dashboardMux);

    JsonDocument doc;
    doc["valid"]     = usage.valid;
    doc["timestamp"] = usage.timestamp;
    doc["model"]     = usage.model;
    doc["stale"]     = usage.stale;
    JsonObject d = doc["dashboard"].to<JsonObject>();
    d["screen"] = displayScreenName();
    d["revision"] = dashboard.revision;
    d["state"] = dashboard.state;
    d["project"] = dashboard.project;
    d["tool"] = dashboard.tool;
    d["target"] = dashboard.target;
    d["message"] = dashboard.message;
    d["elapsedSec"] = dashboard.elapsedSec;
    d["model"] = dashboard.model;
    d["contextTokens"] = dashboard.contextTokens;
    d["contextWindow"] = dashboard.contextWindow;
    d["contextPct"] = dashboard.contextPct;
    d["metricsAvailable"] = dashboard.metricsAvailable;
    d["metricsAgeSec"] = dashboard.metricsAgeSec;
    d["tasksDone"] = dashboard.tasksDone;
    d["tasksTotal"] = dashboard.tasksTotal;
    d["activeCount"] = dashboard.activeCount;
    d["reachable"] = reachable;
    d["proxyConfigured"] = proxyConfigured;

    auto addBlock = [&](const char* key, const UsageBlock& b) {
        JsonObject o = doc[key].to<JsonObject>();
        o["utilization"] = b.utilization;
        o["resetsAt"]    = b.resetsAt;
        o["available"]   = b.available;
    };
    addBlock("fiveHour",    usage.fiveHour);
    addBlock("sevenDay",    usage.sevenDay);
    addBlock("sevenDayOpus", usage.sevenDayOpus);

    String out;
    serializeJson(doc, out);
    AsyncWebServerResponse* response = req->beginResponse(200, "application/json", out);
    response->addHeader("Cache-Control", "no-store");
    req->send(response);
}

static bool validOptionalString(JsonDocument& doc, const char* key, size_t maxLen,
                                AsyncWebServerRequest* req) {
    if (doc[key].isNull()) return true;
    if (!doc[key].is<const char*>()) {
        String error = String("{\"error\":\"") + key + " must be a string\"}";
        req->send(400, "application/json", error);
        return false;
    }
    const char* value = doc[key].as<const char*>();
    if (!value || strlen(value) > maxLen) {
        String error = String("{\"error\":\"") + key + " is too long\"}";
        req->send(400, "application/json", error);
        return false;
    }
    return true;
}

static bool validOptionalBool(JsonDocument& doc, const char* key,
                              AsyncWebServerRequest* req) {
    if (doc[key].isNull() || doc[key].is<bool>()) return true;
    String error = String("{\"error\":\"") + key + " must be a boolean\"}";
    req->send(400, "application/json", error);
    return false;
}

static void markSettingsChanged() {
    portENTER_CRITICAL(&g_dashboardMux);
    g_settingsChanged = true;
    portEXIT_CRITICAL(&g_dashboardMux);
}

static void applySettingsJson(const char* buf, size_t len, AsyncWebServerRequest* req) {
    JsonDocument doc;
    if (deserializeJson(doc, buf, len)) {
        req->send(400, "application/json", "{\"error\":\"parse error\"}");
        return;
    }

    if (!doc.is<JsonObject>()) {
        req->send(400, "application/json", "{\"error\":\"JSON object required\"}");
        return;
    }
    if (!validOptionalString(doc, "sessionKey", sizeof(Settings::sessionKey) - 1, req)
        || !validOptionalString(doc, "proxyUrl", sizeof(Settings::proxyUrl) - 1, req)
        || !validOptionalString(doc, "proxyToken", sizeof(Settings::proxyToken) - 1, req)
        || !validOptionalString(doc, "apPassword", sizeof(Settings::apPassword) - 1, req)
        || !validOptionalBool(doc, "showUsagePct", req)
        || !validOptionalBool(doc, "showProgressBar", req)
        || !validOptionalBool(doc, "show7dPct", req)
        || !validOptionalBool(doc, "showResetTime", req))
        return;

    if (!doc["proxyUrl"].isNull()) {
        const char* url = doc["proxyUrl"].as<const char*>();
        if (url[0] && strncmp(url, "http://", 7) != 0 && strncmp(url, "https://", 8) != 0) {
            req->send(400, "application/json",
                      "{\"error\":\"proxyUrl must use http:// or https://\"}");
            return;
        }
    }
    if (!doc["apPassword"].isNull()) {
        const char* password = doc["apPassword"].as<const char*>();
        if (password[0] && strlen(password) < 8) {
            req->send(400, "application/json",
                      "{\"error\":\"apPassword must be at least 8 characters\"}");
            return;
        }
    }
    if (!doc["refreshMs"].isNull()) {
        if (!doc["refreshMs"].is<uint32_t>()) {
            req->send(400, "application/json", "{\"error\":\"refreshMs must be an integer\"}");
            return;
        }
        uint32_t refreshMs = doc["refreshMs"].as<uint32_t>();
        if (refreshMs < 5000 || refreshMs > 3600000) {
            req->send(400, "application/json",
                      "{\"error\":\"refreshMs must be between 5000 and 3600000\"}");
            return;
        }
    }
    if (!doc["wifi"].isNull()) {
        if (!doc["wifi"].is<JsonArray>() || doc["wifi"].size() > WIFI_SLOTS) {
            req->send(400, "application/json", "{\"error\":\"wifi must contain at most 4 entries\"}");
            return;
        }
        for (JsonVariant entry : doc["wifi"].as<JsonArray>()) {
            if (!entry.is<JsonObject>()) {
                req->send(400, "application/json", "{\"error\":\"invalid wifi entry\"}");
                return;
            }
            JsonObject wifi = entry.as<JsonObject>();
            if ((!wifi["ssid"].isNull()
                 && (!wifi["ssid"].is<const char*>() || strlen(wifi["ssid"].as<const char*>()) > 63))
                || (!wifi["password"].isNull()
                    && (!wifi["password"].is<const char*>() || strlen(wifi["password"].as<const char*>()) > 63))) {
                req->send(400, "application/json", "{\"error\":\"invalid wifi field\"}");
                return;
            }
        }
    }

    Settings s = settingsGet();
    bool restartRequired = false;

    if (!doc["sessionKey"].isNull()) {
        const char* sk = doc["sessionKey"].as<const char*>();
        if (sk && strlen(sk) > 0) {
            if (strcmp(s.sessionKey, sk) != 0)
                s.orgId[0] = '\0';  // new key → force org rediscovery
            snprintf(s.sessionKey, sizeof(s.sessionKey), "%s", sk);
        }
    }
    if (!doc["proxyUrl"].isNull())
        snprintf(s.proxyUrl, sizeof(s.proxyUrl), "%s", doc["proxyUrl"].as<const char*>());
    if (!doc["proxyToken"].isNull()) {
        const char* pt = doc["proxyToken"].as<const char*>();
        if (pt && strlen(pt) > 0)
            snprintf(s.proxyToken, sizeof(s.proxyToken), "%s", pt);
    }
    if (doc["wifi"].is<JsonArray>()) {
        JsonArray wifi = doc["wifi"].as<JsonArray>();
        for (int i = 0; i < WIFI_SLOTS && i < (int)wifi.size(); i++) {
            JsonObject o = wifi[i].as<JsonObject>();
            if (o.isNull()) continue;
            if (!o["ssid"].isNull()) {                  // SSID set even if empty (clears slot)
                const char* ssid = o["ssid"].as<const char*>();
                if (strcmp(wifiSsidAt(s, i), ssid) != 0) restartRequired = true;
                wifiSetSsidAt(s, i, ssid);
            }
            const char* pw = o["password"].as<const char*>();
            if (pw && strlen(pw) > 0) {                 // password only if provided
                if (strcmp(wifiPassAt(s, i), pw) != 0) restartRequired = true;
                wifiSetPassAt(s, i, pw);
            }
        }
    }
    if (!doc["apPassword"].isNull()) {
        const char* pw = doc["apPassword"].as<const char*>();
        if (pw && strlen(pw) >= 8) {
            if (strcmp(s.apPassword, pw) != 0) restartRequired = true;
            snprintf(s.apPassword, sizeof(s.apPassword), "%s", pw);
        }
    }
    if (!doc["refreshMs"].isNull())
        s.refreshMs = doc["refreshMs"].as<uint32_t>();
    if (!doc["showUsagePct"].isNull())    s.showUsagePct    = doc["showUsagePct"].as<bool>();
    if (!doc["showProgressBar"].isNull()) s.showProgressBar = doc["showProgressBar"].as<bool>();
    if (!doc["show7dPct"].isNull())       s.show7dPct       = doc["show7dPct"].as<bool>();
    if (!doc["showResetTime"].isNull())   s.showResetTime   = doc["showResetTime"].as<bool>();

    settingsSave(s);
    markSettingsChanged();
    req->send(200, "application/json", restartRequired
        ? "{\"ok\":true,\"restartRequired\":true}"
        : "{\"ok\":true,\"restartRequired\":false}");
}

static void handlePostSettingsBody(AsyncWebServerRequest* req, uint8_t* data,
                                   size_t len, size_t index, size_t total) {
    if (!isApRequest(req)) {
        if (index == 0) requireApRequest(req);
        return;
    }

    SettingsPostBody* body = static_cast<SettingsPostBody*>(req->_tempObject);
    if (index == 0) {
        body = static_cast<SettingsPostBody*>(calloc(1, sizeof(SettingsPostBody)));
        if (!body) {
            req->send(503, "application/json", "{\"error\":\"out of memory\"}");
            return;
        }
        req->_tempObject = body;
        if (total > SETTINGS_BODY_MAX) {
            body->rejected = true;
            req->send(413, "application/json", "{\"error\":\"request body too large\"}");
            return;
        }
    }
    if (!body || body->rejected) return;
    if (index != body->length || len > SETTINGS_BODY_MAX - body->length) {
        body->rejected = true;
        req->send(400, "application/json", "{\"error\":\"invalid request body\"}");
        return;
    }
    memcpy(body->data + body->length, data, len);
    body->length += len;
    if (index + len >= total) {
        body->data[body->length] = '\0';
        req->_tempObject = nullptr;
        applySettingsJson(body->data, body->length, req);
        free(body);
    }
}

static void handleReset(AsyncWebServerRequest* req) {
    if (!requireApRequest(req)) return;
    settingsReset();
    markSettingsChanged();
    req->send(200, "application/json", "{\"ok\":true,\"restartRequired\":true}");
}

static void handleRefresh(AsyncWebServerRequest* req) {
    if (!requireApRequest(req)) return;
    extern volatile bool g_forceRefresh;
    g_forceRefresh = true;
    req->send(200, "application/json", "{\"ok\":true}");
}

static void handleRestart(AsyncWebServerRequest* req) {
    if (!requireApRequest(req)) return;
    g_restartRequestedAt = millis();
    g_restartRequested = true;
    req->send(202, "application/json", "{\"ok\":true}");
}

// ── Public ──────────────────────────────────────────────────────────

void webServerStart(UsageData& usageData) {
    portENTER_CRITICAL(&g_dashboardMux);
    g_usage = usageData;
    portEXIT_CRITICAL(&g_dashboardMux);

    g_server.on("/",             HTTP_GET, handleRoot);
    g_server.on("/api/settings", HTTP_GET, handleGetSettings);
    g_server.on("/api/status",   HTTP_GET, handleGetStatus);

    g_server.on("/api/settings", HTTP_POST,
        [](AsyncWebServerRequest* req) {
            if (req->contentLength() == 0 && requireApRequest(req))
                req->send(400, "application/json", "{\"error\":\"request body required\"}");
        },
        nullptr,
        handlePostSettingsBody);

    g_server.on("/api/reset", HTTP_POST,
        [](AsyncWebServerRequest* req) { handleReset(req); });

    g_server.on("/api/refresh", HTTP_POST,
        [](AsyncWebServerRequest* req) { handleRefresh(req); });

    g_server.on("/api/restart", HTTP_POST,
        [](AsyncWebServerRequest* req) { handleRestart(req); });

    g_server.onNotFound([](AsyncWebServerRequest* req) {
        if (requireApRequest(req)) req->send(404);
    });
    g_server.begin();
    Serial.println("[Web] Server started on port 80");
}

void webServerUpdateDashboard(const UsageData& usage, const DashboardStatus& status,
                              bool reachable, bool proxyConfigured) {
    portENTER_CRITICAL(&g_dashboardMux);
    g_usage = usage;
    g_dashboard = status;
    g_statusReachable = reachable;
    g_proxyConfigured = proxyConfigured;
    portEXIT_CRITICAL(&g_dashboardMux);
}

bool webServerConsumeSettingsChanged() {
    portENTER_CRITICAL(&g_dashboardMux);
    bool changed = g_settingsChanged;
    g_settingsChanged = false;
    portEXIT_CRITICAL(&g_dashboardMux);
    return changed;
}

void webServerTick() {
    if (g_restartRequested && millis() - g_restartRequestedAt >= 750) ESP.restart();
}
