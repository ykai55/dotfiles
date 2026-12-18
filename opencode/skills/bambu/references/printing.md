# 提交单盘打印

1. 用 `slicing.md` 验收最终工程。使用 `python3 scripts/bambu_lan.py slice <project.3mf> --plate <N> --output-dir <新目录> --output-name <name.gcode.3mf>`，只发送本地重新切片且复核过的单盘包。核对包内 `Metadata/plate_N.gcode` 的实际编号，记录 SHA-256。
2. 通过 HA 读取同一台机器的实时状态，确认空闲、无 HMS 和打印错误、外置存储 `normal`。部分机型 FTPS 只暴露外置存储，`missing` 或 553 时先查 U 盘/存储卡、权限和空间。不要假设内置存储可写。
3. 按 `ams.md` 逐一核对实际用料和左右喷嘴。常见四槽 AMS 的 `ams_mapping` 按工程耗材顺序排列，耗材 ID 从 1 起，物理槽为 `ams_index * 4 + tray_index`（两者从 0 起），未用填 `-1`。校验设备实际索引；外挂、特殊 AMS 和双喷嘴映射按集成当前接口处理，不套用不适用的公式。
4. 用 `python3 scripts/bambu_lan.py preflight <file.gcode.3mf> --plate <N>`，从 stdin 传入刚查询的 JSON 快照，禁止填默认值冒充读数。字段：`print_status`、`hms_errors`、`print_error`、`sd_card_status` 为 HA 原始状态字符串，`ams_mapping` 为整数列表，`trays` 按物理槽号字符串索引，值为 HA 料盘属性（`type`、`color`、`filament_id`、`empty`、`remaining_weight_g`）。非标准映射或缺失信息需人工复核，不能据此自动放行。此检查仅覆盖可比较字段；另查喷嘴、打印板、余量余裕、预设兼容性和料路。留意设备对非 RFID 余量的误报。
5. 需要开打时，必要时开仓灯并恢复，抓取新快照，肉眼检查整个热床。遮挡、旧件、画面过期或无法判断均中止。执行入口的本次清板和开打确认。仅上传时不发启动指令。
6. `python3 scripts/bambu_lan.py upload <file.gcode.3mf> --plate <N> --sha256 <已验收摘要>`。使用唯一远端文件名；FTPS 短连接，核对返回大小。失败或无法核实则中止，不复用残留文件。`ls` 可检查远端目录。
7. 开打前重新核对快照、映射、文件摘要和设备状态；变化则重新验收和确认。通过 `ha_call_service` 调用 `bambu_lab.print_project_file`，按服务定义传 `device_id`、`filepath`、`plate`、`use_ams`、`ams_mapping`，按设备能力设置 `bed_leveling`、`flow_cali`、`layer_inspect` 等。只发送一次。
8. 回读 `prepare` / `running`、任务名、可用的任务 ID、开始时间、实际映射与错误。超时先查设备，绝不盲目重发。若身份或映射异常，立即告警并核实；确认启动后按 `monitoring.md` 安排巡检。
