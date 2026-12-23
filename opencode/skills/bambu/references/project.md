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
  - 若本机已配置 Nextcloud 同步（`bambu.py sync status --offline`），跨电脑接手旧项目前先 `sync list` / `sync pull` 确认云端是否有其他电脑更新过的最新主 `.3mf` 与项目文档。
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
   - 按 `printer.md`、`ams.md` 通过 HA MCP 查询当前设备、喷嘴、打印板和实际装料；未上报的物理配置另核实。自定义预设按 `filament.md` 识别。
   - 若未配置或访问不到，直接跳过进入下一步，不要因此阻塞任务。
2. **其次读取项目已有 `.3mf`**：
   - 从项目主 `.3mf` 或用户提供的参考 `.3mf` 中读取 `printer_model`、`curr_bed_type`、`filament_settings_id`、`filament_type`、`filament_colour`、`extruder_printable_area` 等真实配置。
3. **都无法获取时简短询问用户**：
   - 在写工程前向用户确认机型、喷嘴与实际要用的耗材，避免盲猜。

**核心原则**：
- 严格匹配用户**真实在用的耗材预设**（例如 `Bambu PETG Matte` 与 `Bambu PETG HF` 的打印温度和最大体积流量差近一倍，错配极易导致打印失败）。
- **只保留项目实际用到的耗材槽位**，不要塞入无用耗材。

---

## 四、从 STL 建工程或适配已有 3MF

- **优先使用内置 `preset` / `retarget` 命令**，禁止直接拿未展平的系统子 JSON 传给 `bambu-studio --load-settings`（CLI 不会递归解析 `inherits` 和 `include`，易导致开机/换料宏缺失），也**不要从工作区里随手借旧 `.3mf` 当底板**（避免引入残缺占位 `machine_start_gcode`）：
  - 查本机可用系统与用户预设：`python3 scripts/bambu.py preset list <machine|process|filament> [--match <词>]`
  - 导出单份展平 JSON：`python3 scripts/bambu.py preset flatten <machine|process|filament> '<预设名或filament_id>' --out <new.json>`
  - `python3 scripts/bambu.py retarget <原件.stl或原件.3mf> --out <目标.3mf> --machine '<目标机型预设>' --process '<目标工艺预设>' --filaments '<耗材1,耗材2,...>' [--colors '#RRGGBB,...'] [--bed-type 'Supertack Plate'] [--set wall_loops=3 ...]`
  - STL 直接加载目标预设建工程。用 `inspect` 核对机型、打印板、耗材、对象和工艺；另核对朝向和接地。交付可编辑工程时用 `package` 写入缩略图和中文元信息。
  - `retarget` 会自动递归展平本机系统+用户预设（`inherits` + `include` 并为用户耗材补齐 `type`），加载前清空源工程所有未经信任的 `*_gcode`，调用本地切片器生成完整目标机型配置，自动对齐双喷嘴 `extruder_nozzle_*` 数组、裁掉未使用的多余尾部槽位，并把 `--set` 修改过的工艺字段自动写入 `different_settings_to_system[0]`（双喷嘴 6 元素速度数组支持单值自动广播）。
- 如需手动深度定制多盘/多喷嘴数组布局（如 `filament_self_index` 6 倍展开、`flush_volumes_matrix` `2 × N × N`），应在 `retarget` 产出的目标工程上增量修改，并用真实切片和 `bambu.py validate` 验收。

---

## 五、工程提交与元信息规范（预览图、中文命名、真实描述）

自建或大幅修改后的工程与切片包，在交付或上传打印机前必须完成以下三项整理，避免打印机屏幕上出现「G-code」白板图标、英文内部代号或残留原作者信息：

1. **必带 3D 预览缩略图**：
   - 使用 `python3 scripts/bambu.py slice` 会自动离线渲染并注入 `Metadata/plate_{N}.png`（`512×512`）、`Metadata/plate_{N}_small.png`（`128×128`）、`Metadata/plate_no_light_{N}.png` 与 `Metadata/top_{N}.png`，并同步校正 `_rels/.rels`、`model_settings.config` 和 `3D/3dmodel.model` 指针；对已有 `.3mf` 或 `.gcode.3mf` 可直接运行 `python3 scripts/bambu.py package <file> [--plate N]` 补齐。
2. **清理并重写实际中文元信息（禁止复用旧模板描述）**：
   - 继承旧模板或二创工程时，必须用 `--scrub-origin` 清除原模板/原 MakerWorld 残留的 `DesignModelId`、`DesignProfileId`、`Designer`、`DesignerUserId`、`ProfileUserName` 等字段（除非用户明确要求保留原作者署名）。
   - 用 `--title`、`--description`、`--profile-title`、`--profile-description` 按**当前真实项目名、本次实际改动与各盘真实状态**填写中文描述；运行 `bambu.py inspect` 核对 `stale_origin_keys` 为空且 `metadata` 与现状一致。
3. **直观中文描述性文件名**：
   - 导出给用户或上传到打印机的 `.gcode.3mf` 统一使用清晰的中文描述文件名（如 `工牌卡套_纯黑外壳6件_免支撑.gcode.3mf`、`工牌卡套_补齐内托2件_1黑1白.gcode.3mf`），避免纯英文内部代号，同时避开非法路径字符并保证远端文件名唯一。
