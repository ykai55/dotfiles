# MakerWorld：浏览、下载与评估

保留原链接的语言路径和 `profileId`，核实所选配置。只问打印建议时先看网页，按需下载原件分析。

1. **不要直接用 `curl` / `urllib` 拉取**：
   - MakerWorld 网页受 Cloudflare 反爬保护且下载 `.3mf` 需要登录态，裸 HTTP 请求会被拦截；也不要盲目依赖外接 Chrome DevTools（用户可能未开远程调试）。
2. **优先使用 Orca 内置浏览器 CLI（`orca`）复用登录态**：
   - 先用 `orca tab create --url "<model_url>" --json` 打开模型页，获取稳定的 `browserPageId`；
   - 用 `orca tab show --page <id> --json` 与 `orca snapshot --page <id>` 检查加载状态：
     - 若页面出现 Cloudflare 人机验证或未登录拦截，**严禁尝试自动破解或绕过验证**，直接提醒用户在可见的 Orca 浏览器标签页内手动通过验证/登录后再继续；
     - 若已正常加载到模型详情页，从 `snapshot` 中提取模型标题、作者说明（如组装/吹风机折弯等注意事项）、打印配置列表（层高、盘数、耗时、机型适配）及「下载 3MF」按钮对应的 element ref（如 `e327`）。
3. **打印前必查社区评论区排雷（优先于盲目切片/开打）**：
   - 拿到 MakerWorld 链接后（或仅持有第三方 `.3mf` / 打印机切片包时，可按模型名/STL 名在 MakerWorld 检索原页），**切片与开打前必须先翻看模型页评论区与作者回复**，不能只看标题和默认配置直接下发；
   - 用 `orca scroll` 向下滚动多屏加载评论（视情况切换「热门」与「最新」、展开报错帖回复），结合 `orca eval --page <id> --expression "document.body.innerText"` 重点排查：
     1. **高频炒面与失败位置**（如“刚打 1 小时就散了”“底层悬空沾不到热床”“某盘一直炒面”“打高了晃倒”）；
     2. **默认配置与支撑硬伤**（如默认 `grid` 撞件、缺裙边、空心管内塞废支撑、作者回复中暴露的几何妥协如“因为刀是弯的”）；
     3. **强度、公差与装配痛点**（如榫卯过紧/过松、薄弱连接件易断、外购五金/铝条/胶水清单）；
     4. **耗材与机型反馈**（如夜光/丝绸料偏脆、特定盘高度或热床限制）；
     5. **社区实测改法**（已被多人验证的摆盘、加裙边/支撑、降速或加强方案，注意区分共性缺陷与个别手误）。
   - 向用户汇报排雷结果，把已暴露的高危问题直接转化为 `slicing.md` 中的加固项（并在开打前明确告知风险与改动）。
4. **下载原件并解包核查**：
   - 展开「在 Bambu Studio 中打开」旁的下载菜单后重新 snapshot，使用 `orca download --selector <ref> --path <project_dir>/<name>-original.3mf --page <id> --json` 将原始 `.3mf` 保存到项目目录，**保留原件不直接覆盖**；
   - 解包检查 `Metadata/project_settings.config`、`Metadata/model_settings.config`、网格 `3D/Objects/*.model` 中的 `paint_color`（多色涂装槽位编码：`4`=槽1、`8`=槽2、`0C`=槽3、`1C`=槽4、`2C`=槽5、`3C`=槽6）以及各盘预览图 `Metadata/plate_*.png`；
   - 对照本机实时 AMS 耗材余量与颜色，向用户汇报各盘零件、用色、是否带支撑、评论区排雷结论及预估耗时，确认选盘与配色后再适配本机型并切片。
   - 下载事件未被捕获时先检查下载目录里是否已有本次完整文件，必要时用 `orca click --page <id> --element <ref>`。核对登录提示与文件内容，避免重复下载。
   - `python3 scripts/bambu.py inspect <原件.3mf>` 列出设置、实例和声明槽位；涂色、局部覆盖与实际耗材以网格、预览和重新切片为准。未验证时不要根据文件名断言缺陷已修复。改机型按 `project.md`。
5. **回退路径**：
   - 若当前环境没有 `orca` CLI 或 Orca 浏览器未登录且无法现场操作，再请用户通过桌面浏览器 / Bambu Studio / Bambu Handy 手动下载 `.3mf`（并可同步告知评论区常见踩坑点）后提供本地路径。
