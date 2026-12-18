# MakerWorld：浏览、下载与评估

保留原链接的语言路径和 `profileId`，核实所选配置。只问打印建议时先看网页，按需下载原件分析。

1. **不要直接用 `curl` / `urllib` 拉取**：
   - MakerWorld 网页受 Cloudflare 反爬保护且下载 `.3mf` 需要登录态，裸 HTTP 请求会被拦截；也不要盲目依赖外接 Chrome DevTools（用户可能未开远程调试）。
2. **优先使用 Orca 内置浏览器 CLI（`orca`）复用登录态**：
   - 先用 `orca tab create --url "<model_url>" --json` 打开模型页，获取稳定的 `browserPageId`；
   - 用 `orca tab show --page <id> --json` 与 `orca snapshot --page <id>` 检查加载状态：
     - 若页面出现 Cloudflare 人机验证或未登录拦截，**严禁尝试自动破解或绕过验证**，直接提醒用户在可见的 Orca 浏览器标签页内手动通过验证/登录后再继续；
     - 若已正常加载到模型详情页，从 `snapshot` 中提取模型标题、作者说明（如组装/吹风机折弯等注意事项）、打印配置列表（层高、盘数、耗时、机型适配）及「下载 3MF」按钮对应的 element ref（如 `e327`）。
3. **下载原件并解包核查**：
   - `orca eval --page <id> --expression "document.body.innerText"` 补查作者更新、外购件、组装指南、评论与返图。区分作者说明和个别反馈。展开「在 Bambu Studio 中打开」旁的下载菜单后重新 snapshot。
   - 使用 `orca download --selector <ref> --path <project_dir>/<name>-original.3mf --page <id> --json` 将原始 `.3mf` 保存到项目目录，**保留原件不直接覆盖**；
   - 解包检查 `Metadata/project_settings.config`、`Metadata/model_settings.config`、网格 `3D/Objects/*.model` 中的 `paint_color`（多色涂装槽位编码：`4`=槽1、`8`=槽2、`0C`=槽3、`1C`=槽4、`2C`=槽5、`3C`=槽6）以及各盘预览图 `Metadata/plate_*.png`；
   - 对照本机实时 AMS 耗材余量与颜色，向用户汇报各盘零件、用色、是否带支撑及预估耗时，确认选盘与配色后再适配本机型并切片。
   - 下载事件未被捕获时先检查下载目录里是否已有本次完整文件，必要时用 `orca click --page <id> --element <ref>`。核对登录提示与文件内容，避免重复下载。
   - `python3 scripts/bambu_lan.py inspect <原件.3mf>` 列出设置、实例和声明槽位；涂色、局部覆盖与实际耗材以网格、预览和重新切片为准。未验证时不要根据文件名断言缺陷已修复。改机型按 `project.md`。
4. **回退路径**：
   - 若当前环境没有 `orca` CLI 或 Orca 浏览器未登录且无法现场操作，再请用户通过桌面浏览器 / Bambu Studio / Bambu Handy 手动下载 `.3mf` 并提供本地路径。
