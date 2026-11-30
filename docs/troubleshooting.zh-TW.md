# 疑難排解

先從 HTTP endpoint 開始，這樣可以把 upstream/Proxy 問題與 WiFi、韌體或即時
狀態問題分開。

## 燒錄序列埠不存在或被占用

序列埠由作業系統動態分配，重新插拔後可能改變：

```bash
pio device list
pio run -t upload --upload-port <current-port>
```

macOS 的 `/dev/cu.usbmodem14201` 只是範例。如果不存在，重新插拔開發板，使用
新的 `/dev/cu.usbmodemXXXX`。關閉 PlatformIO serial monitor、Arduino Serial
Monitor、`screen` 與其他可能占用 port 的程式，並確認 USB 線支援資料傳輸。

## AP 或 Portal 無法開啟

- 初次設定要連線到 `ESP32-Claude-Dashboard`，不是家中 WiFi。
- 開啟 `http://192.168.4.1`。
- 若手機 VPN 或行動網路繞過 AP，請暫時關閉。
- 確認開發板有供電，並用 115200 baud 查看 serial monitor。
- 若已修改 AP 密碼，使用新密碼；必要時從 Portal 重設設定。

Portal 刻意只允許從裝置 AP 進入，經 station/LAN 會得到 HTTP 403。

## Proxy 顯示 offline

先檢查 Proxy：

```bash
curl -sS http://<proxy-host>:8787/health
curl -sS -H "Authorization: Bearer <AUTH_TOKEN>" \
  http://<proxy-host>:8787/usage
```

接著確認 ESP32 URL 包含 `/usage`、ESP32 所在 WiFi 能連到主機，且 Portal 的
Proxy bearer token 與 `AUTH_TOKEN` 完全一致。HTTPS 需等開機後 NTP 同步完成。

## 使用量維持 0%、舊資料或 stale

先直接檢查 JSON：

```bash
curl -sS -H "Authorization: Bearer <AUTH_TOKEN>" \
  http://<proxy-host>:8787/usage
```

- `valid: false`：憑證或 upstream 請求失敗。
- `stale: true`：upstream 錯誤時，Proxy 回傳最後一筆成功資料。
- `fetchedAt` 很舊：可能仍在快取或 backoff。
- `fetchedAt` 很新但 `0%`：若使用量低於 1%，可能是真實值。
- `nextRefreshSec`：下一次一般快取允許重新取得的時間。

Proxy 預設每 60 秒在背景重新取得使用量（`POLL_SECONDS`）；上方按鍵長按會要求
`/usage?force=1`，但仍受 50 秒的 `MIN_FETCH_SECONDS` 下限與 429 backoff 限制。不要反覆重啟 Proxy，這可能丟失記憶體
中的 token，並增加 OAuth refresh 壓力。

## OAuth refresh 回傳 HTTP 429

看到：

```text
HTTP 429 from https://platform.claude.com/v1/oauth/token
```

代表 refresh-token grant 被 rate-limit，與 ESP32 燒錄失敗不同，不需要重燒韌體。
保持 Proxy 運作，使用瀏覽器登入恢復：

```bash
export PROXY_URL=https://<proxy-host-or-public-url>
export PROXY_TOKEN=<AUTH_TOKEN>
./scripts/refresh-token.sh
```

script 會讀取 macOS Keychain 憑證（必要時要求使用者執行
`claude auth login --claudeai`），並直接 POST 到 `/credentials`，不需重啟 Proxy。
Linux 可直接 POST 目前的 `.credentials.json`。詳見
[Proxy token 恢復](../proxy/README.md#token-renewal--recovery)。

## Thinking、Model 或 Tokens 空白

使用量與即時狀態是獨立路徑。先查：

```bash
curl -sS -H "Authorization: Bearer <AUTH_TOKEN>" \
  http://<proxy-host>:8787/status
```

Claude Code 活動中 `state` 應為 `thinking` 或 `working`。請檢查
`metricsAvailable`、`model`、`contextTokens` 與 `metricsAgeSec`。如果 state 有變
但 metrics 沒有：

- 終端機 CLI：依[Claude Code hooks](claude-code-hooks.zh-TW.md)設定 status-line wrapper。
- Claude 桌面 app：不會執行 status line。確認 hook script 是新版，且已註冊在
  `UserPromptSubmit`、`PreToolUse`、`PostToolUse` 與 `Stop`；hook 會從 session
  transcript 讀取 metrics。

如果兩者都沒變，檢查啟動 Claude Code 的環境變數、hook 路徑與是否已重啟
Claude Code。

舊版直接 Cookie 模式無法顯示 Claude Code 即時狀態。

## `/usage` 回傳 HTTP 401/403

- 401：Proxy bearer token 遺失或與 `AUTH_TOKEN` 不一致。
- Anthropic 回傳 403：使用了 `claude setup-token` 等 inference token，而非 Claude
  訂閱 OAuth 憑證。
- ESP32 Portal 回傳 403：請求經由 station/LAN，而不是裝置 AP。

## HTTPS 開機後延遲才正常

韌體會驗證 HTTPS 憑證，需要正確系統時間。冷開機後 NTP 可能需要約 15–30 秒；
本地 `http://` 沒有這個憑證時間依賴，但應只限 LAN 使用。

## macOS Proxy 重載

若 Proxy 是由範例 LaunchAgent label 管理：

```bash
launchctl kickstart -k "gui/$(id -u)/com.tingfang.claude-usage-proxy"
curl -sS http://127.0.0.1:8787/health
tail -n 30 ~/Library/Logs/claude-usage-proxy.log
```

請以你自己的 LaunchAgent label 與路徑為準，不要把憑證或私人路徑貼到公開 issue。
