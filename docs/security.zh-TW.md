# 安全性與隱私

本專案會處理 Claude 訂閱憑證、WiFi 設定與即時活動 metadata。請把 Proxy 主機
與 ESP32 都視為敏感裝置。

## 不要把秘密放進專案

不要提交或貼到 issue：

- `.credentials.json` 或 macOS Keychain 匯出檔；
- `accessToken`、`refreshToken`；
- Proxy `AUTH_TOKEN`、`CLAUDE_DASH_TOKEN`；
- Claude 瀏覽器 Cookie header；
- WiFi/AP 密碼、`.env` 或私人 Tailscale URL。

公開範例使用 `<AUTH_TOKEN>`、`<REPO_DIR>` 等 placeholder。憑證檔設定為 `600`，
只允許 Proxy 使用者讀寫，臨時的 Keychain 匯出檔用完即刪除。Proxy 需要寫入權限，
因為 OAuth refresh 可能輪替儲存的 token。

## 三種不同的憑證

| 憑證 | 使用者 | 不可替代為 |
| --- | --- | --- |
| Claude 訂閱 OAuth 物件 | Proxy 呼叫 `/usage` upstream | `claude setup-token` |
| Proxy `AUTH_TOKEN` | ESP32/Claude Code 呼叫 Proxy | Claude OAuth token |
| Claude 瀏覽器 Cookie | 舊版 ESP32 直接 Cookie 模式 | Proxy bearer token |

`claude setup-token` 用於 inference，通常會被訂閱使用量端點以 HTTP 403 拒絕。

## 網路暴露

- ESP32 與 Proxy 同一個網路時，優先使用私有 LAN URL。
- 跨網路使用時採 HTTPS。韌體會驗證 HTTPS 憑證，且開機後需要 NTP 時間。
- 使用 Tailscale Funnel 或公開 reverse proxy 前，務必設定強度足夠且隨機的
  `AUTH_TOKEN`。`/health` 刻意不需認證，只提供 liveness metadata，不是存取控制。
- ESP32 設定 Portal 是 plain HTTP 且只限裝置 AP；第一次使用後立即修改預設
  `dashboard1` 密碼。
- 舊版直接 Cookie 模式會把瀏覽器 Cookie 儲存在 ESP32，並放寬直接 Claude request
  的 TLS 驗證，優先使用 Proxy 模式。

## 資料最小化

Hook normalizer 只傳送有限且清理後的狀態：專案名稱、工具名稱、專案相對路徑、
task counters、模型與 context metrics。沒有 status line 可用時，hook 只會讀取本機
session transcript 的檔尾，從最新一筆 assistant 回應取出模型 ID 與四個 token 計數。
不會傳送 prompt、模型輸出、工具輸出、Cookie、token、shell 指令、transcript 路徑或絕對路徑。Hook 與
status-line delivery 會 fail-open，不讓 Proxy 故障阻塞 Claude Code。

Proxy 回傳正規化使用量百分比、重設時間與即時狀態快照，不提供控制 Claude Code 的通道。

## 公開前檢查

審查完整專案樹，確認沒有本機設定、憑證、產生檔案與機器專用絕對路徑。特別要決定
巢狀 `syrtis-main/` 是否屬於本 repository；它不是本儀表板建置必要項目。加入選定的
根目錄 `LICENSE`，並確認所有公開 URL、repository 名稱與部署範例都指向正確專案。
