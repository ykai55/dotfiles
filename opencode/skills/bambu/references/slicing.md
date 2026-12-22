# 工艺与切片验收

下列机型数字与数组结构属于已用预设的经验值。先核对当前 Studio 版本、机型、喷嘴、材料与可打印区域，再决定是否采用。第三方工程须检查并替换未经信任的机器、换料及耗材 G-code；不得直接执行下载的指令。

1. **`different_settings_to_system` 桌面端静默重置陷阱（头号坑）**：
   - 命令行 `bambu-studio --slice` 会直接读取 `Metadata/project_settings.config` 全量字段；
   - **但 Bambu Studio 桌面端打开 `.3mf` 时，会把任何未登记在 `different_settings_to_system` 里的工艺/耗材修改全部静默还原成系统预设默认值！**
   - 凡是代码里修改过的工艺字段，必须全部写入 `different_settings_to_system[0]`（分号分隔）；修改过的各耗材槽位字段，必须对应写入 `different_settings_to_system[1..N]`。
2. **多部件零间隙贴合 / 叠打必开 `interface_shells = "1"`**：
   - 默认 `0` 时，切片器会把同一对象内不同喷嘴的零间隙接触面判成内部层，直接露出 15% 稀疏填充，并跳过顶/底面、补缝（`Gap infill`）与顶面速度。
3. **双喷嘴机型（如 X2D / H2D）专属规范**：
   - 严守副喷嘴有效打印区 `extruder_printable_area`（如 X2D 副喷嘴从 `X >= 20.5 mm` 起算）。
   - 速度配置（`sparse_infill_speed`、`inner_wall_speed`、`initial_layer_infill_speed` 等）为 **6 元素数组**（前 3 项对应 1 号喷嘴、后 3 项对应 2 号喷嘴），写单值或 2 元素数组会被忽略或错位。
   - 多盘网格列数为 `cols = ceil(sqrt(N))`（`<= 9` 盘为 3 列、`10~16` 盘自动切为 **4 列**），步距 `307.2 mm`（`256 × 1.2`）；增删盘位导致列数变化时须同步重算所有盘的 `origin_x/y`，并维护 `wipe_tower_x` / `wipe_tower_y` 与 `Metadata/filament_sequence.json`。
   - **逐件打印（`by object`）会自动禁用多色擦料塔**；需要擦料塔保换色质量的盘位应保持逐层打印（`by layer`）。
4. **多色首层、细尖与顶面质量**：
   - `initial_layer_line_width` 仅在**全局配置**生效（写在对象上会被忽略）；首层精细图案/细尖可配 `initial_layer_line_width = "0.40"` + 对象级 `elefant_foot_compensation = "0"`、`min_bead_width = "50%"`、`min_feature_size = "15%"`。
   - 首层多色遵循 **「先浅后深」**（同步配置 `first_layer_print_sequence` 与 `filament_sequence.json`），必要时加 **2–3 圈紧凑首层裙边（Skirt）** 排净开机残料（注意核对裙边不超出热床且不触发逐件盘防撞）。
   - 无熨烫顶面若在嵌色弯曲边缘出现空隙点，优先改用 `top_surface_pattern = "monotonic"`（连线折返，替代断头的 `monotonicline`）+ `infill_wall_overlap = "25%"`。
   - 外观窄直壁避免整件设 `seam_position = "random"`，优先用 `aligned` 对齐接缝（或配斜接缝）。
5. **PLA + PETG 异料支撑 / 叠打经验**：
   - 双喷嘴机务必**分喷嘴物理隔离**（绝不让 PLA 与 PETG 共用同一喷嘴，避免串料发脆）。
   - 采用 **`0 mm` Z 间距**；PETG 喷嘴大幅降速（首层 `~30 mm/s`、隔离层 `45–50 mm/s`），**关闭 PETG 侧吹辅助风扇（`0%`）**；贴 PLA 的 PETG 底层用 **`concentric`（同心）** 防卷边，顶层用 **`monotonic`** 保持斜纹一致；无支撑悬空区增加从热床直立的 **PETG 落地锚墙/锚柱**。
   - 若叠打多层希望每层顶面斜纹方向一致，将单层层距凑成**偶数层**（如 `1.80 mm` 件 + `0.60 mm` 3 层 PETG = `12` 层）。
   - **不适用场景**：当零件主体未大面积接地、底部碎块/弧段依赖支撑接触面提供水平抓地力固定时，**不要改用零粘附的 PETG 支撑界面**（易导致浮块滑脱打飞），应优先用同料密集 `normal(auto) snug` 托底支撑。

---

## 交付前验收

`python3 scripts/bambu.py slice <project.3mf> --plate 0 --output-dir <dir> --output-name <new.gcode.3mf>`。0 表示全部盘，正数指定单盘；`--export-3mf` 的文件名相对于输出目录。已有排盘不加 `--arrange`。裸 STL 或跨机型原件先用 `retarget` 补齐目标机型、耗材和工艺。指定 `--slicer` 可锁定切片器。脚本在独立临时目录执行，成功后才发布新文件，拒绝覆盖。官方 X2D 开机/收尾宏中的 `T65279`/`T65535` 触发的 `GCodeProcessor::process_T Invalid T command` 会被归入 `ignored_diagnostics` 单独展示而不误判为失败；其他所有 `[warning]`/`[error]`/`[fatal]` 均计入 `log_issues` 并中止。

`python3 scripts/bambu.py validate <file.gcode.3mf> [--plate <N>]` 检查 ZIP、切片元数据、盘号、越界标记、跳过对象、警告、挤出指令、可用的 MD5，以及 **G-code 完整性红线**（归零 `G28`、喷嘴加热 `M104/M109 >= 150°C`、热床指令 `M140/M190`、拓竹/AMS 进料 `M620` 与 `total_load_time > 0`、`project_settings.config` 中的 `machine_start_gcode` 非残缺占位码）。指定盘号要求包中仅有该盘。`slice` 的 `log_issues` 非零时会保留结构合格的产物供排查并返回失败，单独 `validate` 无法恢复日志，禁止借此绕过复核。仍须检查 stderr 日志、实际盘数、几何及走线。若 OSMesa / GLFW 初始化失败，勿发送残留 G-code，检查图形依赖或在 Studio 桌面端重新导出完整工程。

绝不以“CAD 布尔没报错”或“切片零警告”代替可打印验收，交付 `.3mf` 或开打前必须对**最终文件**完成四步检查：

1. **网格水密与接地稳定性体检**：
   - 自建/改型 STL 用 `trimesh` 核验 `is_watertight == True` 且 `open_edges == 0`；
   - 外部高风险/复杂模型额外核查底层实际接地面积（`Z <= 0.35 mm`）、底弧悬空高度、高宽比与重心侧偏；遇到小接地大高宽比、弧底碎块或底端 `90°` 拼接台阶时，优先规避同层交叉的 `grid` 填充（改 `crosshatch` / `gyroid`），按需配足外/内裙边、`normal(auto) snug` 仅底板密集托床（`support_remove_small_overhang = 0`、`support_interface_spacing <= 0.2`、`independent_support_layer_height = 0` 防层数翻倍）、关闭侧吹辅助扇（`0%`）及分区降速。
2. **真实切片零警告**：按上面流程检查最终交付版本，逐盘核对耗时、重量、支撑、耗材槽位及警告。无法验收时标明未通过及具体原因。
3. **关键层 G-code 走线抽查（必要时出图肉眼核对）**：
   - 核对所有零件、裙边、擦料塔的实际坐标均在可用热床范围内（含副喷嘴 `X >= 20.5 mm` 且 `<= 256 mm`）且无重叠；
   - 对带支撑、弧底悬空、细长高筒或社区评论报过翻车的盘位，抽查或渲染**首层（`Z=0.2`）、支撑衔接层、空心内腔层与高段层**的实际 G-code 走线，确认：① 裙边确实包住所有落地段而非漏包；② 支撑托床连续无断层空洞，且未向深空心腔体内部塞入拆不出的废支撑；③ 无同层交叉刮撞、无悬空孤岛漏撑。
   - 核对首层耗材打印顺序、冲刷量（`M620.10 ... L...`）、关键层实际速度（`G1 F...`）与分区 `M220`/`M104` 注入指令，且确认原机 `layer_change_gcode` 中的 `M73 L` / `M991` 层进度指令完整未被覆盖（分区宏优先写在 `before_layer_change_gcode`）。
4. **桌面端防重置核对**：核对导出 `.3mf` 里的 `different_settings_to_system` 已覆盖所有修改过的工艺/耗材/机型字段，确保桌面端打开后完整生效。

---

## 贴热床多色精细 Logo 通用工艺参数

在卡套、铭牌、外壳等需要把精细多色 Logo 朝下贴热床（face-down）打印的场景中，以下参数组合已实测验证、可直接复用于任意 Logo（0.4 mm 喷嘴下建议最细笔画 `>= 0.35 mm`）：

- **首层打印顺序（先浅后深）**：在 `model_settings.config` 的 `<plate>` 与 `Metadata/filament_sequence.json` 中显式设置 `first_layer_print_sequence` 先打浅色（如白）再打深色（如黑），防止深色残料拖丝污染浅色底面。
- **薄壁与细尖角填充**：`wall_generator = arachne`、`min_bead_width = 50%`、`min_feature_size = 15%`、`detect_thin_wall = 1`、`elefant_foot_compensation = 0`（关闭大象脚补偿避免首层 Logo 边缘留缝）、`infill_wall_overlap = 25%`、`top_surface_pattern = monotonic`。
- **黑白双向嵌色深度策略**：
  - **深底浅标（如黑底白标）**：Logo 厚度做 **3 层（`0.60 mm`）实心浅色**，防止深底透过浅标显灰。
  - **浅底深标（如白底黑标）**：Logo 做 **2 层阶梯内缩**（第 1 层满轮廓 `0.20 mm` + 第 2 层向内缩 `0.25 mm`），减少深色边缘透过半透浅色底显现黑影，同时换料次数减半。
- **深→浅高冲刷量**：深色切回浅色时加大冲刷量（如黑→白 `>= 800~1080 mm³`），避免换回浅色后大面发灰。
