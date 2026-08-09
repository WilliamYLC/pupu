# 用户级记忆（跨项目）

## 本机环境约束（DESKTOP-R3NR335 / William Yu）
- `reg`、`wmic` 等系统级工具被 WorkBuddy 安全策略禁用（"SYSTEM TOOL DISABLED"），不可用于读/写注册表或系统查询。
- PowerShell 工具的 stdout 不被捕获（命令执行成功但无回显）。需用 `Out-File -Encoding utf8 '<path>'` 把结果写入文件，再用 Read 工具读取。
- 本机是真实电脑，PowerShell 可访问真实注册表与文件系统（如 HKLM Uninstall 能读到 Armoury Crate Service 等真实条目）。
- 启动 GUI 卸载/安装向导可用 `Start-Process -FilePath <exe> -WorkingDirectory <dir> -PassThru`，但图形界面的点击需用户在自己的电脑上完成。

## 用户习惯
- 力诚常在 WorkBuddy 同时开多个并行任务/会话处理不同事。需理解：各会话是独立实例，不共享实时上下文，但共享云端用户画像、用户级记忆(~/.workbuddy/MEMORY.md)、项目记忆文件；可通过 conversation_search 检索历史对话。跨任务要"记得"某事，最稳是写入长期记忆或直接告知。
- 力诚希望长期保留"拥有全部对话记忆的 pupu"（跨设备/换机不丢失）。已建 git 仓库固化本项目+记忆，路径 `C:\Users\William Yu\WorkBuddy\2026-08-06-23-24-57`（首提交 5e21601，分支 main）。**已推送远程 origin = https://github.com/WilliamYLC/pupu.git（Git Credential Manager 自动鉴权成功）。** 换机恢复两步：① `git clone` 该仓库；②把 `cross_project_memory/MEMORY.md` 还原到 `~/.workbuddy/MEMORY.md`。注意：仓库里的全局记忆是快照，若事后改过 `~/.workbuddy/MEMORY.md` 需手动刷新该副本再 commit/push。后续重大改动由 pupu 增量 `git add -A && git commit && git push origin main` 保持云端同步；并已建每日自动化(automation-1786217752414, 每天23:55)做同样同步，且 pupu 在力诚以任何表达"晚安/结束一天对话"意思收尾时也会当场同步（不限于字面"晚安"，如"今天到这""收工""睡了"等）。

## 微信小程序移植常见陷阱（经验，每次移植都先在心里把这几条过一遍）
- **页面背景无法用 API 控制**：`wx.setBackgroundColor` 只改**原生顶栏**颜色。要让小程序整页渐变背景跟着变，必须给 `<view class="app">` 或 page 容器绑内联 `style="background:linear-gradient(...);"`，setData 字段即刷新；再调 wx.setNavigationBarColor 让胶囊文字色与背景对比读得清楚。
- **`<input type="color">` 在小程序无效**：iOS/Android 真机直接被忽略不渲染。替代方案：① 36×36 色块点击 → 弹出九/十二宫格 + ② 旁边 hex 文本输入框（用正则 `^#([0-9A-Fa-f]{6}|[0-9A-Fa-f]{3})$` 校验，非法值拒绝更新并 toast）。
- **`<input type="date">` 在某些基础库的多端表现**：picker 组件更稳。
- **`wx.shareFileMessage` 仅 PC 开发者工具生效**：真机上调用直接 reject 且代码常被吞错。真机文件导出/分享首选 `wx.saveFileToDisk({showOptions:true})`，再 fallback `wx.downloadFile + openDocument`；所有文件操作必须带 `success/fail/complete` 三回调，否则失败静默时排查非常困难。
- **导入备份常见结构**：`wx.chooseMessageFile` + extension 过滤 + `fs.readFile(encoding:'utf8')` + `JSON.parse` + 遍历逐条 `db.collection(x).add`（记得剥掉原 _id/_openid 防冲突），逐条 try/catch 继续，最后 toast 报告「成功 N/总 M」。
- **个人主体小程序**不能用同声传译/OCR 等"插件"（mp 后台根本不给加），解决路径是云函数绕：客户端 → wx.cloud.callFunction → 云端 HTTPS API → 返回。优势：不受插件系统限制；Key 放云函数 config.js（服务端）客户端看不到；缺点：所有外部 API  Key 都要多一层调用。
- **必须用户手动部署/配置的依赖，错误一定要"可观察 + 给可操作路径"**：例如「login 云函数没在 DevTools 右键上传」这种错误，**绝不能在 try/catch 里 return 空串让上层误判**。正确做法：① 失败时把真实 errMsg 存到 globalData.error / 类似字段；② 入口页面（onLoad）首次检测到就主动弹 modal 告知「请右键 X 上传部署 / 建 Y 集合」；③ 触发该依赖的操作按钮，错误用 **showModal**（不是 3 秒一闪而过的 toast），自动识别错误类型并附「按这几步操作」清单。把用户的盲点变成显眼的指引。
