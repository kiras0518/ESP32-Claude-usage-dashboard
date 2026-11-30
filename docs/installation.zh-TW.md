# 第一次安裝指南

本文件帶新使用者從空白專案到 LILYGO T-Display S3 正常顯示。推薦架構會把
Claude 憑證留在另一台 Python Proxy 主機，ESP32 只作為唯讀顯示器。

## 1. 事前準備

- LILYGO T-Display S3（ESP32-S3 N16R8、內建 ST7789 顯示器）。
- USB-C 資料線；只有充電功能的線材無法燒錄。
- VS Code + PlatformIO extension，或 PlatformIO CLI。
- ESP32 與 Proxy 主機都能連線的 WiFi。
- 若需要使用量，需先在 Claude Code 登入 Claude 訂閱帳號。
- Python 3.10+（Proxy 與測試使用；Proxy 本身只依賴 Python 標準函式庫）。

需要跨網路使用時，另外準備私有 HTTPS reverse proxy，或使用主機層級的
Tailscale Funnel。ESP32 不會執行 Tailscale client。

## 2. 取得專案並先建置

把 `<repository-url>` 換成公開專案 URL：

```bash
git clone <repository-url>
cd ESP32-claude-usage-display-v3
pio run
```

第一次建置會自動下載 `platformio.ini` 宣告的 ESP32 toolchain 與函式庫。

## 3. 找到序列埠並燒錄

保持開發板連線，先列出目前序列埠：

```bash
pio device list
pio run -t upload --upload-port <detected-port>
pio device monitor -b 115200
```

macOS 常見格式是 `/dev/cu.usbmodemXXXX`，但重新插拔或進入 bootloader 後尾碼
可能改變。請永遠使用 `pio device list` 當下列出的值，不要沿用其他電腦或舊指令
中的 port。

如果 PlatformIO 顯示 port 不存在，重新插拔 USB、關閉 serial monitor，再執行
`pio device list`，用新的 port 重試。請參考[疑難排解](troubleshooting.zh-TW.md#燒錄序列埠不存在或被占用)。

## 4. 開啟裝置 Portal

第一次開機後，開發板會建立：

| 項目 | 預設值 |
| --- | --- |
| WiFi AP | `ESP32-Claude-Dashboard` |
| AP 密碼 | `dashboard1` |
| Portal | `http://192.168.4.1` |

1. 用手機或電腦連線到 AP。
2. 開啟 `http://192.168.4.1`。
3. 至少加入一組 station WiFi。
4. 在共用環境使用前先修改 AP 密碼。
5. 儲存；若 Portal 要求，請重新啟動裝置。

ESP32 連上 station WiFi 後 AP 仍會保留。Portal 刻意只允許從裝置 AP 進入，
使用 LAN 位址會得到 HTTP 403。

## 5. 啟動 Proxy

Proxy 應執行在能長時間運作的主機，例如 Mac、Linux server、Raspberry Pi 或 NAS。
systemd、API 與憑證恢復方式請看[Proxy 維運](../proxy/README.md)。

在 macOS/Linux 做快速本機測試：

```bash
cd proxy
export CREDENTIALS_FILE=/path/to/.credentials.json
export AUTH_TOKEN="$(openssl rand -hex 32)"
python3 claude_usage_proxy.py
```

憑證必須是 Claude Code `/usage` 使用的**Claude 訂閱 OAuth 物件**，包含
`accessToken`、`refreshToken` 與 `expiresAt`。不要換成 `claude setup-token`；
那是 inference-scoped token，通常會讓使用量端點回傳 HTTP 403。

## 6. 先驗證 Proxy

```bash
curl -sS http://<proxy-host>:8787/health
curl -sS -H "Authorization: Bearer <AUTH_TOKEN>" \
  http://<proxy-host>:8787/usage
curl -sS -H "Authorization: Bearer <AUTH_TOKEN>" \
  http://<proxy-host>:8787/status
```

`/usage` 應包含 `valid`、`fiveHour`、`sevenDay` 與 `fetchedAt`；`/status` 應包含
`state`、`model`、`contextTokens`、`metricsAvailable` 與 `metricsAgeSec`。

如果 `valid` 是 false 或 `stale` 是 true，先修好 Proxy 憑證或 upstream；ESP32
無法把 upstream 的無效回應修正成有效資料。

## 7. 設定 ESP32 連線

在裝置 Portal 輸入完整的 usage endpoint，包含 `/usage`：

```text
http://192.168.1.10:8787/usage
https://<node>.<tailnet>.ts.net/usage
```

**Proxy Bearer Token** 填入 Proxy 的 `AUTH_TOKEN`。使用 Proxy 模式時，
**Claude Cookie Header** 留空，儲存並重新啟動。

韌體會自動推導同層的 `/status` URL。修改 Proxy Python 程式或文件後，不需要重新
燒錄 ESP32。

## 8. 加入 Claude Code 即時狀態（可選）

使用量與即時活動是兩條不同資料路徑。即使使用量正常，如果沒有 hooks 或
status-line wrapper，Thinking/Model/Tokens 仍可能是空白。請依照
[Claude Code hooks](claude-code-hooks.zh-TW.md)設定：

```bash
export CLAUDE_DASH_URL=http://<proxy-host>:8787
export CLAUDE_DASH_TOKEN=<AUTH_TOKEN>
```

接著在 `~/.claude/settings.json` 加入 hook，並包住原本的 status-line command。
Hook 傳送生命週期/工具狀態，wrapper 傳送最新的模型/context metrics；兩者都會
fail-open，不應阻塞 Claude Code。

## 9. 成功時應看到什麼

1. `/health` 顯示 Proxy 正在執行。
2. 需要認證的 `/usage` 有最近的 `fetchedAt`。
3. Claude Code prompt 或工具事件後，`/status` 會改變。
4. ESP32 在 refresh interval 後顯示使用量，Claude Code 工作中顯示 Thinking/Working。

第一次 HTTPS 請求可能因 ESP32 尚在等待 NTP 同步而短暫顯示 Proxy error，開機後
約等待 15–30 秒即可。

## 之後更新

- 韌體變更：重新建置，並使用當下的 port 燒錄。
- Proxy 或 hook 變更：只需重新載入 Proxy 或 Claude Code；不需要重燒韌體。
- macOS LaunchAgent Proxy：執行 `launchctl kickstart -k
  "gui/$(id -u)/com.tingfang.claude-usage-proxy"`，再檢查 `/health` 與 log。
- OAuth refresh 回傳 HTTP 429 時，依照[Proxy token 恢復](../proxy/README.md#token-renewal--recovery)
  使用瀏覽器登入恢復；不要反覆重啟。
