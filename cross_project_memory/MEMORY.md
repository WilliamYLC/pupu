# 用户级记忆（跨项目）

## 本机环境约束（DESKTOP-R3NR335 / William Yu）
- `reg`、`wmic` 等系统级工具被 WorkBuddy 安全策略禁用（"SYSTEM TOOL DISABLED"），不可用于读/写注册表或系统查询。
- PowerShell 工具的 stdout 不被捕获（命令执行成功但无回显）。需用 `Out-File -Encoding utf8 '<path>'` 把结果写入文件，再用 Read 工具读取。
- 本机是真实电脑，PowerShell 可访问真实注册表与文件系统（如 HKLM Uninstall 能读到 Armoury Crate Service 等真实条目）。
- 启动 GUI 卸载/安装向导可用 `Start-Process -FilePath <exe> -WorkingDirectory <dir> -PassThru`，但图形界面的点击需用户在自己的电脑上完成。

## 用户习惯
- 力诚常在 WorkBuddy 同时开多个并行任务/会话处理不同事。需理解：各会话是独立实例，不共享实时上下文，但共享云端用户画像、用户级记忆(~/.workbuddy/MEMORY.md)、项目记忆文件；可通过 conversation_search 检索历史对话。跨任务要"记得"某事，最稳是写入长期记忆或直接告知。
