# 裝置參考

## 顯示狀態

| 畫面 | 顯示時機 |
| --- | --- |
| **Idle** | 沒有 Claude Code 即時活動；顯示主要 5 小時或 fallback 7 天使用量 |
| **Thinking** | Claude 正處理 prompt；顯示經過時間、context tokens 與模型 |
| **Working** | 工具執行中；顯示工具、目標、task 進度與經過時間 |
| **Done** | 工作階段完成；短暫顯示確認訊息 |
| **Stopped** | Claude Code 回報錯誤/失敗；按鍵解除 |
| **Usage** | 手動詳細頁，顯示 5 小時、7 天與可選 Opus 列 |
| **Offline** | Proxy 無法連線；保留最後一次使用量 |
| **Sleep** | 手動睡眠或十分鐘沒有操作 |

Proxy 模式的待機畫面標示 `READY`；舊版直接 Cookie 模式因沒有 Claude Code 活動
來源，會標示 `NO LIVE STATUS`。

## 實體按鍵

| 按鍵 | 短按 | 長按一秒 |
| --- | --- | --- |
| 上方 / KEY（GPIO 14） | 切換 Usage 詳細畫面 | 立即重新取得使用量 |
| 下方 / BOOT（GPIO 0） | 讓畫面睡眠/喚醒 | 循環亮度：100% → 60% → 25% → 5% |

同時按住兩個按鍵會抑制個別按鍵動作。睡眠時暫時使用 5% 背光，喚醒後恢復選定
亮度；新的 Thinking/Working 活動會讓畫面回到主畫面。

## Portal 設定

Portal 位於 `http://192.168.4.1`，只接受從裝置 AP 進入的請求。秘密值只能寫入，
`GET /api/settings` 不會回傳。

| 設定 | 預設/限制 | 用途 |
| --- | --- | --- |
| WiFi Networks | 最多四組 | Station 網路；選擇訊號最強的已設定網路 |
| Usage Proxy URL | 空白 | 完整 `/usage` endpoint；空白時使用舊版 Cookie 模式 |
| Proxy Bearer Token | 空白 | 可選的 Proxy `AUTH_TOKEN`；不回傳 |
| Claude Cookie Header | 空白 | 舊版模式的瀏覽器 Cookie；不回傳 |
| Refresh Interval | 30,000 ms；5,000–3,600,000 ms | 裝置使用量輪詢間隔 |
| AP Password | `dashboard1`；至少 8 字元 | 裝置 AP 密碼 |
| Primary % | 啟用 | 顯示 5 小時，無資料時 fallback 到 7 天 |
| Progress Bar | 啟用 | 顯示使用量進度條；Working task 進度固定顯示 |
| 7-day % | 啟用 | 詳細頁顯示 7 天列 |
| 7-day Opus % | 停用 | 有資料時顯示 7 天 Opus 列 |
| Reset Time | 啟用 | 顯示重設倒數 |

## Portal API

以下路由都需要從裝置 AP 發出的請求：

| 方法 | 路由 | 用途 |
| --- | --- | --- |
| `GET` | `/` | Portal HTML |
| `GET` | `/api/settings` | 目前非秘密設定 |
| `POST` | `/api/settings` | 驗證並儲存設定 |
| `GET` | `/api/status` | 目前使用量、dashboard 狀態與畫面 |
| `POST` | `/api/refresh` | 要求裝置立即取得資料 |
| `POST` | `/api/reset` | 還原韌體預設值 |
| `POST` | `/api/restart` | 短暫延遲後重新啟動 |

Proxy API（`/health`、`/usage`、`/status`、`/state`、`/credentials`）請參考
[`proxy/README.md`](../proxy/README.md)。
