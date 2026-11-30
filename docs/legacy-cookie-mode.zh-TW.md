# 舊版直接 Cookie 模式

強烈建議使用 Proxy 模式。只有在無法提供 Proxy 主機，且能接受把瀏覽器 session
憑證儲存在 ESP32 時，才使用此模式。

## 這個模式的差異

- 裝置 Portal 的 **Usage Proxy URL** 留空。
- 把完整的瀏覽器 `Cookie` request header 填入 **Claude Cookie Header**。
- 韌體會從 `claude.ai` 找到 organization ID，再直接呼叫使用量端點。
- 不提供 Claude Code hooks、Thinking/Working、Model 與 Tokens。
- 直接 request 使用放寬的 TLS 驗證，不應在不受信任的網路使用。

## 設定方式

1. 用桌面瀏覽器登入 <https://claude.ai>。
2. 開啟開發者工具，切換到 **Network**。
3. 重新載入頁面，選取一個 `claude.ai` request。
4. 複製完整的 **Request Headers → Cookie** 值。
5. 連線到 `ESP32-Claude-Dashboard`，開啟 `http://192.168.4.1`。
6. 貼到 **Claude Cookie Header**，並讓 **Usage Proxy URL** 保持空白。
7. 儲存並重新啟動裝置。

絕對不要把 Cookie 貼到 issue、聊天、截圖或公開文件；它等同有效的瀏覽器
session 憑證。

## 移除或輪替

- 在 Portal 清空 **Claude Cookie Header**，儲存並重新啟動。
- 在瀏覽器登出 Claude，或從帳號安全性/session 管理頁撤銷該 session。
- 若裝置遺失或暴露，立即輪替 session 並修改裝置 AP 密碼。

直接 request 失效時，不要先假設是韌體問題；Cookie 可能已過期或被撤銷。較安全
的恢復方式是改用 Proxy 模式。
