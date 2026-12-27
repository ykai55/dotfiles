# 提交单盘打印

日常使用 `bambu.py preflight --mapping=...` 获取实时状态。仅排障时可用 `python3 scripts/bambu.py preflight <file.gcode.3mf> --plate <N> --snapshot <snapshot.json>` 离线复查（`--snapshot -` 从标准输入读取）。快照须含 `print_status`、`print_error`、`hms_errors`、`sd_card_status`、整数列表 `ams_mapping` 和按物理槽编号索引的 `trays`。离线结果不核实设备身份和实时状态，不能用于授权开打；`print` 仅接受实时模式。

1. 外部 MakerWorld 模型先按 `makerworld.md` 查完**社区评论区排雷**，再用 `slicing.md` 验收最终工程与关键层走线。使用 `python3 scripts/bambu.py slice <project.3mf> --plate <N> --output-dir <新目录> --output-name <中文描述名.gcode.3mf> [--scrub-origin --title '<标题>' --description '<实际改动与本盘说明>']`，只发送本地重新切片且复核过的单盘包。核对包内 `Metadata/plate_N.gcode` 的实际编号、确认 `checks.has_thumbnail` 为 `true`（确保打印机屏幕显示 3D 预览图而非 G-code 占位符）、无旧模板残留描述，并记录 SHA-256。
2. 通过 HA 读取同一台机器的实时状态，确认空闲、无 HMS 和打印错误、外置存储 `normal`。部分机型 FTPS 只暴露外置存储，`missing` 或 553 时先查 U 盘/存储卡、权限和空间。不要假设内置存储可写。
3. 按 `ams.md` 逐一核对实际用料和左右喷嘴。常见四槽 AMS 的 `ams_mapping` 按工程耗材顺序排列，耗材 ID 从 1 起，物理槽为 `ams_index * 4 + tray_index`（两者从 0 起），未用填 `-1`。校验设备实际索引；外挂、特殊 AMS 和双喷嘴映射按集成当前接口处理，不套用不适用的公式。
4. `python3 scripts/bambu.py preflight <file.gcode.3mf> --plate <N> --mapping=2,-1,0` 自动读取实时状态。映射仅为示例，必须按实际替换。当 HA 未返回 `remaining_weight_g` 但原厂 RFID 料盘有有效百分比（`remain_enabled: true` 且 `remain >= 5`）时，脚本按标准 1 kg 卷乘 0.8 保守安全系数（每 1% 折算 8 g）校核余量；无 RFID/重量读数的第三方料盘在获得用户明确确认耗材足够后传 `--confirm-sufficient 2`（可重复或逗号分隔，无需估算剩余克数），若有实称净重也可传 `--remaining 2=150`。若设备存在非阻断 HMS 提示（如无关槽位进料阻力告警且 `print_error` 为 `off`），先核实 `hms_errors_details` 并获用户明确同意忽略后可加 `--ignore-hms`。另查喷嘴、打印板、余量余裕、预设兼容性和料路。只支持四槽 AMS 标准映射，非标准设备和未知状态不得放行。
5. **打印前同步工程与信息文档到 Nextcloud（防多电脑遗漏）**：先运行 `python3 scripts/bambu.py sync status --offline`。
   - 若已配置：运行 `bambu.py sync log <项目目录> --status pre-print --gcode <file.gcode.3mf> --plate <N> --mapping <映射> --note '<改动与排雷摘要>'` 更新打印台账，再运行 `bambu.py sync push <项目目录> --gcode <file.gcode.3mf>` 将主 `.3mf`、原件、信息文档（`README.md`/`AGENTS.md`/`PRINT_LOG.md`）和本次验收切片包归档到 Nextcloud；若网络异常或同步失败，向用户明确报告后再决定是否继续。
   - 若当前电脑尚未配置：主动提醒用户可在对话中直接提供 **Nextcloud 地址、用户名和密码（推荐应用密码）** 由本 Skill 立即代配（详见 `sync.md`）；如用户暂不配置，记录“本次未归档”后继续。
6. 需要开打时，空闲检查热床若原为关灯，可临时开仓灯抓取新快照并在拍完后关闭，肉眼检查整个热床。遮挡、旧件、画面过期或无法判断均中止。向用户确认开打时，**必须显眼单列预计打印耗时（折算为分钟/小时，例如 `约 38 分钟`）与预计用料**，执行入口的本次清板和开打确认。仅上传时不发启动指令。
7. `python3 scripts/bambu.py upload <file.gcode.3mf> --plate <N> --sha256 <已验收摘要>`。使用唯一远端文件名；FTPS 短连接，核对返回大小。失败或无法核实则中止，不复用残留文件。`ls` 可检查远端目录。
8. `python3 scripts/bambu.py print <file.gcode.3mf> --plate <N> --mapping=<映射> --sha256 <已确认摘要>` 预览，沿用已确认的 `--confirm-sufficient`、`--remaining` 或 `--ignore-hms`，远端重命名时加 `--remote <根目录文件名>`。核实预览中的校准项、设备、快照和料盘均符合本次授权，变化则重新确认。只有取得本次清板与开打确认后才能追加 `--bed-clear --confirm-print --execute`。脚本从 FTPS 回读远端文件比对摘要，再查状态后提交一次。禁止绕过失败检查。
9. 回读 `prepare` / `running`、任务名、可用的任务 ID、开始时间、实际映射、**预计剩余耗时与预计完工时间（ETA）**及错误，并明确汇报给用户。确认启动后**打开并保持仓灯常亮**（打印机自带的炒面/首层/挂坨等 AI 检测功能依赖仓内照明），随后按 `monitoring.md` 安排巡检。超时先查设备，绝不盲目重发。若身份或映射异常，立即告警并核实。
