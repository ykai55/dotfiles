---
name: bambu-studio-3mf
version: 1.0.0
description: "拓竹（Bambu Studio）`.3mf` 3D 打印工程的创建、多盘迭代维护、设备与耗材匹配及切片验收规范。当用户要求生成、更新、打包、排盘、配置多色/异料支撑/叠打或排查拓竹 `.3mf` 工程问题（含 X2D/H2D 双喷嘴与 AMS 场景）时使用。"
---

# 拓竹（Bambu Studio）`.3mf` 工程维护规范

在为拓竹打印机生成或迭代 `.3mf` 工程时，应把 `.3mf` 视为**与用户共同维护的活工程文件**，而不是一次性导出产物。先遵守顶层协作与排盘原则，再在交付前跑完技术暗坑与真切片验收。

---

## 一、单项目单工程 + 多盘管理

- **一个项目尽量只维护一个主 `.3mf` 工程**（例如 `out/<project>.3mf`），不要每次微调就散落 `v1.3mf`、`v2_fix.3mf`、`final_test.3mf`，除非用户明确要求单独建临时原型。
- **用「多盘（Plates）」组织不同迭代与用途**，放进同一个 `.3mf` 中：
  - 生产批量盘 vs. 单套验收盘
  - 局部快速验证小样盘（如 20–50 分钟的局部关键结构/叠打测试块）
  - 不同配色、摆放方向或结构路线对比（如燕尾轨 vs. 直角台阶轨、平铺 vs. 叠打）
- 每个盘都起**清晰直观的中文盘名**（`plater_name`），让用户在 Bambu Studio 里一眼分清哪盘干什么。
- 多盘尽量复用同一套母网格 / 母对象模板，避免几何更新后各盘不同步。

---

## 二、与用户桌面端保存动作的配合

用户经常会在 Bambu Studio 桌面端打开工程、手动调整耗材/颜色/排盘并点 **保存**。磁盘上的主 `.3mf` 是双方的共享真相源：

- **修改工程前**：
  - 先检查磁盘上当前主 `.3mf` 的最新内容（`Metadata/project_settings.config`、`Metadata/model_settings.config` 及修改时间）。
  - **尊重并继承用户刚保存的改动**（设备型号、打印板类型、实际耗材预设与颜色、盘位顺序、自定义覆盖参数），不要盲目用旧模板或旧备份把用户的手动调整冲掉。
  - 若用户提到自己在软件里改了颜色/耗材/参数，同步把构建脚本里的默认值也对齐过去。
- **覆写工程后**：
  - **Bambu Studio 桌面端不会自动热重载磁盘上被覆写的 `.3mf`**。务必明确提醒用户：**先关闭已打开的旧窗口，再重新打开 `.3mf`**（切勿在旧窗口里直接点保存，否则会把刚改好的工程冲回去）。
  - 顺手给出 1–2 个肉眼可核对的标记（例如新增盘名、左侧橙色高亮的关键参数），方便用户确认加载的是最新版。

---

## 三、生成前先感知实际设备与耗材（避免生成多余耗材）

不要凭空硬塞一堆用户机子上根本没装的耗材或错误预设。按以下优先级确定设备与耗材列表：

1. **优先查在线设备与已装载耗材（条件允许时）**：
   - 若当前环境接了 `home_assistant` MCP、本机 `bambu-lan` CLI 或其他打印机查询工具，可先查当前设备的机型、喷嘴口径、打印板以及 AMS / 料架里**实际装的耗材类型、子型号与颜色**；
   - 若未配置或访问不到，直接跳过进入下一步，不要因此阻塞任务。
2. **其次读取项目已有 `.3mf`**：
   - 从项目主 `.3mf` 或用户提供的参考 `.3mf` 中读取 `printer_model`、`curr_bed_type`、`filament_settings_id`、`filament_type`、`filament_colour`、`extruder_printable_area` 等真实配置。
3. **都无法获取时简短询问用户**：
   - 在写工程前向用户确认机型、喷嘴与实际要用的耗材，避免盲猜。

**核心原则**：
- 严格匹配用户**真实在用的耗材预设**（例如 `Bambu PETG Matte` 与 `Bambu PETG HF` 的打印温度和最大体积流量差近一倍，错配极易导致打印失败）。
- **只保留项目实际用到的耗材槽位**，不要塞入无用耗材。

---

## 四、拓竹 `.3mf` 常见工程暗坑（打包必查）

1. **`different_settings_to_system` 桌面端静默重置陷阱（头号坑）**：
   - 命令行 `bambu-studio --slice` 会直接读取 `Metadata/project_settings.config` 全量字段；
   - **但 Bambu Studio 桌面端打开 `.3mf` 时，会把任何未登记在 `different_settings_to_system` 里的工艺/耗材修改全部静默还原成系统预设默认值！**
   - 凡是代码里修改过的工艺字段，必须全部写入 `different_settings_to_system[0]`（分号分隔）；修改过的各耗材槽位字段，必须对应写入 `different_settings_to_system[1..N]`。
2. **多部件零间隙贴合 / 叠打必开 `interface_shells = "1"`**：
   - 默认 `0` 时，切片器会把同一对象内不同喷嘴的零间隙接触面判成内部层，直接露出 15% 稀疏填充，并跳过顶/底面、补缝（`Gap infill`）与顶面速度。
3. **双喷嘴机型（如 X2D / H2D）专属规范**：
   - 严守副喷嘴有效打印区 `extruder_printable_area`（如 X2D 副喷嘴从 `X >= 20.5 mm` 起算）。
   - 速度配置（`sparse_infill_speed`、`inner_wall_speed`、`initial_layer_infill_speed` 等）为 **6 元素数组**（前 3 项对应 1 号喷嘴、后 3 项对应 2 号喷嘴），写单值或 2 元素数组会被忽略或错位。
   - 多盘默认按 3 列、`307.2 mm`（`256 × 1.2`）网格排布；增删盘位时同步维护 `wipe_tower_x` / `wipe_tower_y` 与 `Metadata/filament_sequence.json`。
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

---

## 五、交付前强制验收闭环

绝不以“CAD 布尔没报错”代替可打印验收，交付 `.3mf` 前必须对**最终文件**完成三步检查：

1. **网格水密检查**：用 `trimesh` 核验所有导出的 STL / 子网格均满足 `is_watertight == True` 且 `open_edges == 0`（相切/共面产生的微小开放边在 CAD 侧修干净）。
2. **真实切片零警告**：调用 `bambu-studio --slice 0 --outputdir <tmp> --export-3mf sliced.3mf <project>.3mf`（或指定盘号），确认返回码为 `0` 且 `Metadata/slice_info.config` 中无异常警告。
3. **回读 G-code 抽查**：
   - 核对所有零件、裙边、擦料塔的实际坐标均在可用热床范围内（含副喷嘴 `X >= 20.5 mm` 且 `<= 256 mm`）且无重叠；
   - 核对首层耗材打印顺序、冲刷量（`M620.10 ... L...`）与关键层实际速度（`G1 F...`）；
   - 核对导出 `.3mf` 里的 `different_settings_to_system` 已覆盖所有修改字段，确保桌面端打开后完整生效。
