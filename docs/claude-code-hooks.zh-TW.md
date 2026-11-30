# Claude Code hooks 與即時狀態

使用量百分比與 Claude Code 即時狀態是兩條不同的資料路徑：

```text
Anthropic /api/oauth/usage ──> Proxy /usage ──> ESP32 使用量畫面
Claude Code hooks ───────────> Proxy /state ──> ESP32 狀態畫面
Claude Code status line ─────> Proxy /state ──> 模型/context metrics
Claude Code hooks（備援）────> Proxy /state ──> 模型/context metrics
```

因此 `/usage` 正常，不代表 Thinking、Model、Tokens 一定會有資料。

## 環境變數

請在啟動 Claude Code 的同一個環境設定：

```bash
export CLAUDE_DASH_URL=http://<proxy-host>:8787
export CLAUDE_DASH_TOKEN=<與 Proxy AUTH_TOKEN 相同>
```

這裡要使用 Proxy base URL，不是 ESP32 的 `/usage` URL。沒有設定 Proxy
`AUTH_TOKEN` 時，才可以省略 `CLAUDE_DASH_TOKEN`。

## 生命週期與工具 hook

把下列事件加入 `~/.claude/settings.json`，並把 `<REPO_DIR>` 換成專案的絕對路徑：

```json
{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "PreToolUse": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "PostToolUse": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "PostToolUseFailure": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "TaskCreated": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "TaskCompleted": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "StopFailure": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "PostModelSwitch": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}],
    "SessionEnd": [{"hooks": [{"type": "command", "command": "<REPO_DIR>/scripts/claude-dashboard-hook.py", "async": true}]}]
  }
}
```

如果原本已有 `hooks`，請合併事件，不要覆蓋其他設定。接著執行：

```bash
chmod +x <REPO_DIR>/scripts/claude-dashboard-hook.py
```

Hook 只傳送專案名稱、工具名稱、專案相對路徑、task counters 與生命週期狀態等
清理後欄位，不會傳送 prompt、回覆、工具輸出、Cookie、token、shell 指令或絕對
路徑。Proxy 失敗時會 fail-open，不會阻塞 Claude Code。

專案也保留 `scripts/claude-state-hook.sh` 給舊版安裝使用；它會送出 legacy
`start`/`beat`/`stop` 事件。新安裝應使用上面的 Python hook，讓生命週期狀態與
清理後的工具 metadata 走同一條整合路徑。

## Model 與 context tokens

Thinking 畫面的 Model 與 Tokens 來自 Claude Code 的 structured status-line JSON。
保留原本的 status-line command，使用 adapter 包住它：

```json
{
  "statusLine": {
    "type": "command",
    "command": "/usr/bin/python3 <REPO_DIR>/scripts/claude-dashboard-statusline.py -- <原本的 status-line command 與參數>"
  }
}
```

Wrapper 會把相同 stdin 傳給原本的 command，保留 stdout、stderr 與 exit code，並
平行傳送 metrics。`contextTokens` 是最近一次確認的 context 快照，不是模型串流
期間即時增加的 token 計數；過舊的 metrics 會標成 stale，而不是顯示猜測值。

### 沒有 status line 時（Claude 桌面 app）

Claude 桌面 app 不會執行 `statusLine` command，所以 wrapper 在桌面 app 下不會送出
metrics。作為備援，lifecycle hook 會在 `UserPromptSubmit`、`PreToolUse`、
`PostToolUse` 與 `Stop` 之後讀取 session transcript 檔尾，以最新一筆主對話
assistant 回應送出 metrics 事件：

- `model`：縮短後的模型 ID（例如 `Opus 5.5`）。
- `contextTokens`：`input_tokens + cache_creation_input_tokens +
  cache_read_input_tokens + output_tokens`。

Transcript 沒有 `contextWindow` 與 `contextPct`，這條路徑下兩者維持 `0`；Thinking
畫面沒有用到它們。若 status line 也有執行，兩條路徑回報同一個 session，以最新的值為準。

## 驗證即時狀態路徑

1. 從包含上述環境變數的同一個 shell 啟動 Claude Code。
2. 執行：

   ```bash
   curl -sS -H "Authorization: Bearer <AUTH_TOKEN>" \
     http://<proxy-host>:8787/status
   ```

3. 送出 prompt 或執行工具後，再查一次。
4. 確認 `state`、`updatedAgoSec`、`model`、`contextTokens` 與
   `metricsAvailable` 有合理變化。
5. 最後才檢查 ESP32 畫面。

需要安全的送達診斷時，設定 `CLAUDE_DASH_DEBUG=1`；script 只記錄錯誤類型，不會
記錄 URL、token 或 response body。

## 欄位空白的常見原因

- 啟動 Claude Code 的 shell/GUI 沒有拿到 `CLAUDE_DASH_URL` 或 token。
- 加錯 `settings.json`，或修改後沒有重新啟動 Claude Code。
- 直接替換 status-line command，沒有用 wrapper 包住原本 command。
- 裝置使用舊版直接 Cookie 模式；該模式沒有即時活動。
- `/status` 有變化，但 `metricsAvailable` 是 false，因為 status-line 沒有輸出預期的 structured JSON。
