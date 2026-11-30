# Claude 用量即時同步技術規格

狀態・第一階段已實作，待部署與硬體驗收

## 1. 需求摘要

目前 ESP32 開機後會立即讀取 Proxy，但 Proxy 可能持續提供數日前的 OAuth 快取。已確認執行中的 Proxy 仍是 `1.3.1`，目前憑證已過期，OAuth refresh 持續回應 429，而已完成的 `1.4.0` status-line 合併尚未部署。

本次目標如下。

- 可用憑證與網路正常時，5h／7d 用量最晚在上游變化後 90 秒內反映到 `/usage`。
- Claude Code 活動時，status line 仍可作為低延遲推送來源。
- Proxy 重啟後立即還原最後有效觀測，並清楚標示資料時間與過期狀態。
- 沿用現有 ESP32 每 30 秒輪詢和 `/usage` JSON 契約，第一階段不燒錄韌體。
- 避免背景輪詢、裝置輪詢和手動刷新形成重複的上游請求。

範圍為單機、單一 Claude 帳號。多帳號、遠端共享 Proxy 和裝置推送連線不在本階段。

## 2. 現有程式分析

| 模組 | 現況 | 問題 |
| --- | --- | --- |
| `src/main.cpp` | 開機立即讀 `/usage`，之後預設每 30 秒輪詢 | 裝置只會取得 Proxy 已有資料，重新插電不會創造新觀測 |
| `proxy/claude_usage_proxy.py` | `/usage` 觸發 OAuth 讀取，正常快取 600 秒 | 最多延遲 10 分鐘，refresh 429 時可退避 4 小時 |
| Proxy credentials cache | 第一次讀檔後使用記憶體副本 | Claude Code 更新 credentials 檔案後，長駐 Proxy 不會重新載入 |
| Proxy usage cache | OAuth 與 status-line 快照只放在記憶體 | Proxy 重啟後失去最後有效觀測 |
| status-line wrapper | 可推送 5h／7d `rate_limits` | 只有 Claude Code 產生 status line 時才有新資料 |
| Syrtis | 60 秒輪詢、50 秒下限、共享 in-flight task、last-good 行為 | 可沿用其節流與請求合併原則 |

可重用既有的正規化、429 header 解析、Bearer 驗證、status-line payload、ESP32 JSON 解析與長按強制刷新介面。

## 3. 技術方案

### 3.1 架構

```mermaid
flowchart LR
    CC[Claude Code] --> SL[Status-line wrapper]
    SL -->|POST /state| UM[Usage merger]
    CF[Credentials file] --> CW[Credential watcher]
    CW --> BG[Background poller]
    AU[Anthropic oauth/usage] --> BG
    BG --> UM
    UM --> DS[Atomic disk snapshot]
    DS --> UM
    UM -->|GET /usage| ESP[ESP32]
```

Proxy 啟動時先載入磁碟快照，再啟動背景更新。status-line 和 OAuth 都產生標準化的 `UsageObservation`，由同一個 merger 依視窗合併。HTTP handler 只讀取已合併狀態，必要時等待正在執行的刷新，避免每台裝置直接驅動上游流量。

### 3.2 用量觀測模型

```json
{
  "schemaVersion": 1,
  "savedAt": 1795740000,
  "windows": {
    "fiveHour": {
      "utilization": 64,
      "resetsAt": "2026-11-27T12:00:00Z",
      "observedAt": 1795739970,
      "source": "oauth"
    }
  }
}
```

- 每個視窗獨立保存 `utilization`、`resetsAt`、`observedAt` 和 `source`。
- `source` 僅接受 `oauth`、`statusline`，若後續批准標頭探測則加入 `headers`。
- merger 選擇 `observedAt` 最新的合法觀測。時間相同時，優先採用 `statusline`。
- 觀測時間超過 120 秒後標記 `stale`，數值仍可作為最後已知值。
- 到達 `resetsAt` 後，該視窗改為 unavailable，不能把上一週期數字顯示為目前用量。
- 寫入快照不保存 access token、refresh token、session ID、原始上游 payload 或專案名稱。

### 3.3 憑證重載

Proxy 保存 credentials 檔案的 `(device, inode, size, mtime_ns)` signature。每次背景週期及強制刷新前執行 `stat`。

1. signature 未變時沿用記憶體 credentials。
2. signature 改變時，在 credential lock 內重新讀取並驗證 JSON。
3. 新 access token 或較新的 `expiresAt` 取代記憶體副本。
4. 成功接受外部新憑證後，清除 token refresh backoff、usage retry deadline，立即排程一次 OAuth 讀取。
5. 檔案暫時不存在、寫入中或格式錯誤時保留記憶體副本，下一個週期重試。
6. Proxy 自行刷新並成功寫檔後，同步更新 signature，避免下一輪重複載入。

憑證變更是唯一可提前結束 refresh-token 429 退避的事件。裝置輪詢和一般 status-line 事件不會繞過退避。

### 3.4 背景更新與 single-flight

- `POLL_SECONDS` 預設 60 秒。
- `MIN_FETCH_SECONDS` 預設 50 秒，與 Syrtis 的節流策略一致。
- Proxy 啟動後立即排程第一次更新。若磁碟快照仍新鮮，HTTP 可先回應快照。
- 同一時間最多一個 OAuth usage request。背景輪詢、`/usage?force=1` 和 credentials 更新共享同一個 in-flight refresh。
- 第二個呼叫者等待既有 refresh，HTTP 最多等待 3 秒。逾時後回傳 last-good 並標示 stale。
- HTTP 429 優先使用 `Retry-After` 或 rate-limit reset header。沒有 header 時，usage endpoint 預設退避 30 分鐘，token refresh endpoint 預設退避 4 小時。
- 正常 `/usage` 不直接建立額外上游請求。它讀取 merger 狀態，背景資料超過 120 秒時可喚醒 poller。
- `/usage?force=1` 保留給裝置長按刷新，但仍遵守 50 秒請求下限與 single-flight。
- 加入 0–5 秒隨機 jitter，避免服務重啟後固定撞在同一秒。

### 3.5 快照持久化

- `STATE_FILE` 預設為 `$XDG_STATE_HOME/claude-usage-proxy/usage-snapshot.json`，未設定時使用 `~/.local/state/claude-usage-proxy/usage-snapshot.json`。
- 目錄權限為 `0700`，檔案為 `0600`。拒絕 symlink、非一般檔案、非目前使用者所有或超過 64 KiB 的快照。
- 先寫入同目錄暫存檔，再以原子 rename 取代正式快照。寫入失敗時保留上一版。
- status-line 或 OAuth 接受新觀測後立即排程寫入。短時間連續更新可在 250 ms 內合併為一次寫入。
- 啟動還原時驗證 schema、欄位範圍、未來時間偏差和 reset 狀態。任何錯誤採 cold fallback，不阻止 Proxy 啟動。
- 快照只作為 last-good。載入後仍立即嘗試取得新資料。

### 3.6 HTTP 相容性與可觀測性

保留既有 `valid`、`fiveHour`、`sevenDay`、`sevenDayOpus`、`fetchedAt`、`stale` 和 `nextRefreshSec`。舊韌體會忽略新增欄位。

每個視窗新增以下欄位。

```json
{
  "source": "oauth",
  "observedAt": 1795739970,
  "dataAgeSec": 30,
  "stale": false
}
```

頂層新增 `refreshState`、`lastRefreshAt`、`lastRefreshError`。錯誤內容只保留分類和 HTTP status，不包含 token、URL query 或完整 upstream body。

`/health` 新增 `snapshotLoaded`、`credentialState`、`lastSuccessAgeSec`、`retryInSec`。這些欄位不得暴露憑證內容。

### 3.7 選用的標頭探測

Syrtis 在 OAuth usage 不適用於 inference-only token 時，發送最小 `/v1/messages` 請求並解析 `anthropic-ratelimit-unified-*` headers。此操作會產生實際推論與少量額度消耗。

第一階段只完成介面邊界與測試替身，不啟用真實探測。若使用者批准，後續加入 `HEADER_PROBE_ENABLED=1`，最短間隔 300 秒，只在 OAuth 無可用觀測時執行。

## 4. 啟動與狀態轉移

```mermaid
stateDiagram-v2
    [*] --> Restoring
    Restoring --> Ready: valid snapshot
    Restoring --> Empty: no valid snapshot
    Ready --> Refreshing: startup poll
    Empty --> Refreshing: startup poll
    Refreshing --> Ready: success
    Refreshing --> Backoff: 429 or refresh failure
    Backoff --> Refreshing: deadline reached
    Backoff --> Refreshing: new credentials accepted
    Backoff --> Ready: status-line observation
```

若 Proxy 重啟時存在合法快照，ESP32 第一次 `/usage` 即可取得 last-good。若快照跨過 reset，該視窗回 unavailable，等待背景刷新。這避免顯示錯誤的上一週期百分比。

## 5. 風險與處理

| 風險 | 處理方式 |
| --- | --- |
| 60 秒輪詢仍觸發上游限速 | 50 秒下限、single-flight、header-driven backoff、jitter |
| credentials 正在被另一程序原子替換 | 以 signature 偵測，讀取失敗保留記憶體版本並重試 |
| Proxy crash 造成快照損壞 | 同目錄暫存檔和原子 rename，損壞時 cold fallback |
| 系統時間錯誤 | 拒絕超過 60 秒的未來觀測，NTP 恢復後重新判斷 |
| last-good 被誤認為即時資料 | 回傳 `dataAgeSec`、`source`、`stale`，reset 後禁止沿用 |
| 新 JSON 欄位超出 ESP32 parser 容量 | 在硬體或等價 fixture 驗證，必要時只在 debug endpoint 提供詳細欄位 |
| status-line 和 OAuth 更新競爭 | 依每個視窗的 `observedAt` 合併，舊觀測不可覆蓋新觀測 |

## 6. 工作拆分與部署

1. 抽出 `UsageObservation`、merger、freshness 和 reset 判斷，補齊單元測試。
2. 實作安全磁碟快照、啟動還原和寫入合併。
3. 實作 credentials signature、外部更新重載及 backoff reset。
4. 實作 background poller、single-flight、等待上限和 jitter。
5. 將 `/usage`、`/health` 改為讀取合併狀態，保留舊欄位契約。
6. 保留並整合已完成的 status-line `rateLimits` 推送。
7. 先更新 Proxy 服務並重啟，確認版本與 health，再以現有 ESP32 驗收。
8. 觀察至少一個 5h reset 週期，再決定是否啟用標頭探測或調整間隔。

部署前需要重新取得有效 Claude credentials。新服務啟動後不得沿用目前已過期的 11 月 18 日 access token 作為成功驗收依據。

## 7. 測試策略與驗收

| 層級 | 情境 | 驗收結果 |
| --- | --- | --- |
| Unit | 新舊觀測、合法 0%、晚到事件 | 每個視窗選擇最新合法觀測 |
| Unit | observedAt 未來值、reset 已過 | 拒絕未來值，reset 視窗 unavailable |
| Unit | credentials signature 改變 | 重載新 token、清除 backoff、喚醒 poller |
| Unit | credentials 暫時損壞 | 保留記憶體 token，不覆蓋 last-good |
| Unit | 快照權限、symlink、超限、壞 JSON | 安全拒絕並 cold fallback |
| Integration | 三個呼叫同時要求刷新 | 只發出一個上游 request |
| Integration | OAuth 429 後 status-line 更新 | `/usage` 立即採用推送觀測 |
| Integration | Proxy restart | 第一個 `/usage` 還原 last-good，背景刷新隨後更新 |
| Integration | credentials 在退避期間更新 | 不等待原 deadline，使用新 token 刷新成功 |
| Contract | 新 `/usage` 給現有 ESP32 parser | 成功解析且畫面資料不回歸 |
| Hardware | 裝置拔插後啟動 | Wi-Fi 連線後第一次輪詢顯示 last-good，90 秒內更新為目前值 |
| Soak | 運行 24 小時 | 無重複並行 request、無失控重試、快照持續可還原 |

完成條件如下。

- Proxy 報告新版本，服務檔案與執行版本一致。
- 有效 credentials 和正常網路下，連續觀測資料年齡不超過 90 秒。
- 上游失敗時保留 last-good 並顯示 stale，跨 reset 後不顯示上一週期百分比。
- 不更新韌體即可通過拔插裝置驗收。

## 8. 待確認事項

1. 是否批准第二階段加入 `/v1/messages` 標頭探測。建議預設關閉，只有 OAuth 長期不可用且沒有 status-line 觀測時才由設定啟用。
2. 第一階段保留現有全畫面 `STALE DATA`。若希望分別標示 5h 和 7d 的 freshness，需要後續更新 ESP32 韌體。
