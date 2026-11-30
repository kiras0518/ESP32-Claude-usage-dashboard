# Claude 使用量儀表板 — LILYGO T-Display S3

[English](README.md) | 繁體中文

![ESP32-S3](https://img.shields.io/badge/ESP32--S3-N16R8-blue?style=flat-square)
![PlatformIO](https://img.shields.io/badge/PlatformIO-Arduino-orange?style=flat-square)
![ST7789](https://img.shields.io/badge/ST7789-320x170_Color_LCD-white?style=flat-square)
![WiFi](https://img.shields.io/badge/WiFi-AP%2BSTA-teal?style=flat-square)

這是一個給 **LILYGO T-Display S3** 使用的唯讀 Claude 儀表板，會把 Claude
使用量限制與經過清理的 Claude Code 活動，顯示在開發板的 320×170 LCD 上。

![LILYGO T-Display S3 上的 Claude 使用量儀表板](docs/tdisplay.jpg)

## 目前功能

- 顯示 5 小時、7 天，以及可選的 7 天 Opus 使用量。
- 顯示 Claude Code 的 **Thinking**、**Working**、**Done** 與 **Stopped** 狀態。
- Claude Code 有提供這些指標時，顯示目前模型與最新的 status-line context token 快照。
- Proxy 暫時離線時保留最後一次成功的使用量資料。
- 提供僅限裝置 AP 使用的設定入口：`http://192.168.4.1`。
- 支援推薦的 Proxy 模式，以及舊版直接 Cookie 模式。

裝置是唯讀的，不能核准權限、回答問題、控制 Claude Code，或替 Anthropic
送出 prompt。

## 推薦架構

```text
Claude Code hooks/status line ──POST /state──┐
                                             ▼
Anthropic OAuth 使用量 ──> Python Proxy ──HTTP(S)──> ESP32-S3 ──> LCD
                            /usage、/status          （只傳使用量與狀態）

ESP32-S3 ──WiFi AP──> 瀏覽器： http://192.168.4.1
```

Proxy 會把 Claude 訂閱憑證留在另一台主機。ESP32 只儲存 Proxy URL 與可選的
Proxy bearer token。Claude Code hooks 只傳送有限且經過清理的活動資訊，不會
傳送 prompt、回覆、Cookie、token、shell 指令或絕對路徑。

## 第一次安裝

請依照完整的[第一次安裝指南](docs/installation.zh-TW.md)：

1. 安裝 PlatformIO 並連接 LILYGO T-Display S3。
2. 使用 `pio device list` 找到目前的序列埠後，建置並燒錄韌體。
3. 連線到 `ESP32-Claude-Dashboard` AP，開啟設定頁面。
4. 在可以長時間運作的主機上部署 Python Proxy。
5. 設定 Claude 訂閱 OAuth 憑證與 Proxy bearer token。
6. 若要顯示即時狀態，加入 Claude Code hooks 與 status-line wrapper。
7. 在裝置 Portal 輸入 Proxy `/usage` URL 與 bearer token。
8. 先驗證 `/health`、需要認證的 `/usage` 與 `/status`，再處理顯示問題。

最簡單的做法是把 Proxy 放在與 ESP32 同一個 LAN。需要跨網路存取時，請把它放在
私有 HTTPS reverse proxy 後，或使用主機層級的 Tailscale Funnel。

## 文件導覽

| 文件 | 用途 |
| --- | --- |
| [第一次安裝](docs/installation.zh-TW.md) | 初次安裝、燒錄、Portal、Proxy 與驗證 |
| [Proxy 維運](proxy/README.md) | 憑證、端點、部署、快取、重新整理與 API JSON |
| [Claude Code hooks](docs/claude-code-hooks.zh-TW.md) | Thinking/Working、模型、tokens 與 `settings.json` |
| [舊版 Cookie 模式](docs/legacy-cookie-mode.zh-TW.md) | 進階替代方案、限制與 Cookie 移除 |
| [裝置參考](docs/device-reference.zh-TW.md) | 畫面、按鍵、Portal 設定與 API |
| [疑難排解](docs/troubleshooting.zh-TW.md) | 燒錄、WiFi、0%、stale、HTTP 429 與即時狀態 |
| [安全性](docs/security.zh-TW.md) | OAuth 憑證、bearer token、Cookie 與公開曝露 |

## 硬體與支援的韌體目標

目前測試目標是 **LILYGO T-Display S3**、ESP32-S3 N16R8，內建 ST7789
320×170 顯示器，不需要外接配線。開發板定義、顯示器腳位、按鍵與
PlatformIO environment 位於 [`platformio.ini`](platformio.ini) 與
[`src/config/config.h`](src/config/config.h)。

其他 ESP32 開發板不是直接替換即可使用，因為韌體依賴該開發板的顯示器配線、
ESP32 WiFi/TLS、FreeRTOS 與 Preferences 行為。

## 資料路徑與限制

| 模式 | 使用量來源 | Claude Code 即時狀態 | 安全性 |
| --- | --- | --- | --- |
| Proxy（推薦） | Proxy 取得 `https://api.anthropic.com/api/oauth/usage` | 有，透過 `/state` 與 `/status` | OAuth 憑證留在 Proxy 主機 |
| 直接 Cookie（舊版） | 裝置直接呼叫 `claude.ai` | 無 | 瀏覽器 Cookie 儲存在 ESP32，且放寬 TLS 驗證 |

使用量百分比是 Anthropic 使用量端點回傳的值。當端點回報低於 1% 時，
`0%` 可能是正常值；但 stale、憑證失效或 rate-limit backoff 也可能讓畫面
看起來不變。修改韌體前，先檢查 `/usage` 的 `valid`、`stale` 與 `fetchedAt`。

Proxy 的背景 poller 預設每 60 秒重新取得使用量（`POLL_SECONDS`），裝置則每
30 秒向 Proxy 輪詢一次。裝置上方按鍵長按會要求 `/usage?force=1`，但 Proxy 仍會
限制真正的 OAuth 請求最短間隔 50 秒（`MIN_FETCH_SECONDS`），並遵守 upstream
backoff。反覆重啟
不能繞過 OAuth rate limit。

## 開發

```bash
pio run
pio device list
pio run -t upload --upload-port <detected-port>
pio device monitor -b 115200
```

Python 測試：

```bash
python3 -m unittest discover -s scripts -p 'test_*.py'
cd proxy && python3 -m unittest discover -s . -p 'test_*.py'
```

序列埠消失與 sandbox 測試環境的 localhost 限制，請看[疑難排解](docs/troubleshooting.zh-TW.md)。

## 安全性與公開前檢查

不要提交 `.credentials.json`、Keychain 匯出的檔案、`AUTH_TOKEN`、Claude
Cookie 或 `.env`。請使用獨立且足夠隨機的 Proxy bearer token，並在第一次設定
後立即修改裝置 AP 預設密碼。透過 Tailscale Funnel 或其他公開 HTTPS reverse
proxy 暴露 Proxy 前，請先閱讀[安全性文件](docs/security.zh-TW.md)。

目前專案內仍有開發用本機檔案，以及一個巢狀的 `syrtis-main/` 參考目錄。首次
公開 push 前應先審查它們；該參考專案不是本儀表板的建置必要項目。本專案目前
也尚未在根目錄提交 `LICENSE`，公開前請先確認要使用 MIT 或其他授權並加入檔案。

## 授權

目前尚未提交根目錄 `LICENSE`。第一次公開釋出前，請選擇並加入正式授權條款。
