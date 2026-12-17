---
name: bambu-studio-3mf
version: 1.3.0
description: "拓竹（Bambu Studio）`.3mf` 3D 打印工程的创建、从 MakerWorld 下载模型、多盘迭代维护、设备与耗材匹配、切片验收，以及通过 Home Assistant + 局域网 FTPS 远程提交打印、摄像头空板复核、打印巡检防炒面急停与 AMS 远程烘干规范。当用户要求下载 MakerWorld 模型、生成/更新/排盘 `.3mf`、配置多色/异料支撑/叠打、排查切片问题、提交打印任务、盯盘巡检或控制 AMS 烘干时使用。"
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

---

## 五、交付前强制验收闭环

绝不以“CAD 布尔没报错”代替可打印验收，交付 `.3mf` 前必须对**最终文件**完成三步检查：

1. **网格水密检查**：用 `trimesh` 核验所有导出的 STL / 子网格均满足 `is_watertight == True` 且 `open_edges == 0`（相切/共面产生的微小开放边在 CAD 侧修干净）。
2. **真实切片零警告**：调用 `bambu-studio --slice 0 --outputdir <tmp> --export-3mf sliced.3mf <project>.3mf`（或指定盘号），确认返回码为 `0` 且 `Metadata/slice_info.config` 中无异常警告。
3. **回读 G-code 抽查**：
   - 核对所有零件、裙边、擦料塔的实际坐标均在可用热床范围内（含副喷嘴 `X >= 20.5 mm` 且 `<= 256 mm`）且无重叠；
   - 核对首层耗材打印顺序、冲刷量（`M620.10 ... L...`）与关键层实际速度（`G1 F...`）；
   - 核对导出 `.3mf` 里的 `different_settings_to_system` 已覆盖所有修改字段，确保桌面端打开后完整生效。

---

## 六、远程提交打印、巡检急停与 AMS 烘干规范

当本机已配置打印机局域网凭据与 Home Assistant（`bambu_lab` 集成）时，可按以下标准流程远程操作打印机；若未配置或访问不到，改由用户在桌面端发送，切勿硬编码或猜凭据。

### 1. 凭据发现与安全底线
- 优先从本机私有凭据目录（如 `~/.config/opencode/secrets/` 下的打印机配置 JSON、Access Code 文件、Home Assistant Token 文件）动态读取地址、设备 ID 与鉴权凭据。
- **严禁**在对话输出、日志、脚本或任何 Git 仓库中打印、回显或提交明文 Access Code、Token、内网 IP 或设备序列号。
- 涉及实体名、通知服务名与设备 ID 时，优先调用 Home Assistant REST API（`/api/states`、`/api/services`、`/api/template`）实时查询发现，不写死特定设备标识。

### 2. 打印前强制安全复核（不可跳过）
未经用户确认且未通过以下检查，**严禁直接下发打印任务**：
1. **打印机空闲无报错**：确认 `print_status` 为 `idle` / `finish` 且 `hms_errors == off`。
2. **摄像头肉眼确认空板**：先通过 HA 打开仓灯（`light.<prefix>_chamber_light`），拉取 `/api/camera_proxy/camera.<prefix>_camera` 快照并**实际看图确认热床完全清空**；若热床上仍有未取出的旧打印件，立即中止并展示照片请用户清板。
3. **外置存储就绪检查**：确认 `sd_card_status == normal`。**注意**：X2D / H2D 等机型的局域网 FTPS（端口 `990`）只挂载外置 U 盘/存储卡，不挂载机身内置 eMMC；若 `sd_card_status == missing`，FTPS 会报 `553 Could not create file`，此时需提醒用户插 U 盘或改用桌面端发送。
4. **耗材槽位核对**：回读各 AMS 槽位的实际材质与颜色，与切片文件 `Metadata/slice_info.config` 中的 `<filament id="...">` 逐一对齐。

### 3. 上传切片与启动打印流程
1. **导出单盘可打切片**：用 `bambu-studio --slice <plate> --outputdir <dir> --export-3mf <name>.gcode.3mf <project>.3mf` 生成切片包（注意 `--export-3mf` 接收相对 `--outputdir` 的文件名）。
2. **Implicit FTPS 上传**：使用 `curl -sS -k --user "bblp:<access_code>" -T <local>.gcode.3mf ftps://<printer_ip>:990/<remote>.gcode.3mf` 上传到打印机外置存储，并复核远端文件大小一致。
3. **调用 HA 启动打印**：调用 `POST /api/services/bambu_lab/print_project_file`，传入 `device_id`、`filepath`、`plate`（与 `.gcode.3mf` 内 `Metadata/plate_<N>.gcode` 一致）、`use_ams: true`、`ams_mapping` 以及必要的校准项（通常开启 `bed_leveling`、`flow_cali`、`layer_inspect`）。
   - **`ams_mapping` 槽位换算规则**：按工程耗材槽 0-based 索引排列，每个位置填物理槽号 `ams_idx * 4 + tray_idx`（如 AMS 1 的 A1=0、A3=2，AMS 2 的 B1=4），未使用槽填 `-1`。
4. **开机回读确认**：等待数秒后复核 `print_status` 变为 `prepare` / `running`、`hms_errors == off`，并检查 `task_name` 属性里的实际 `ams_mapping` 与预期 100% 一致。

### 4. 打印中定时巡检、防炒面急停与 HA 通知
- **默认自动开启定时巡检**：凡是通过远程流程成功启动打印并完成开机回读确认后，**默认自动挂载定时巡检任务**（无需再等用户确认是否开启，除非用户明确表示不需要巡检）。
- **巡检周期与内容**：常规每 **15 分钟**巡检一次（接近尾声时可在最后几分钟改短定时器收尾）：拉取层数、进度、剩余时间、HMS 状态，并**抓拍实时摄像头照片肉眼核查**是否存在炒面、脱板、翘边、喷嘴挂坨或严重拉丝。
- **异常自动处置**：一旦确认炒面/脱板/严重异常或出现 HMS 报错：
  1. 立刻调用 HA `POST /api/services/button/press` 触发 `button.<prefix>_pause` 暂停打印；
  2. 立刻通过 HA 推送高优告警通知，并取消后续巡检定时任务，向用户附上异常照片与状态说明。
- **完工收尾**：确认进度 `100%` / `finish` 且降床后，抓拍最终成品照，通过 HA 推送完工通知并取消巡检定时任务。
- **HA 通知通道避坑**：优先查询 `/api/services` 中的 `notify` 域，定向推送到当前活跃的 `notify.mobile_app_*` 与 `notify.persistent_notification`；**慎用 `notify.notify` 全局广播**（若 HA 中残留已停用/离线旧手机，`notify.notify` 容易直接返回 HTTP 500 导致推送失败）。

### 5. AMS 远程烘干安全规范
- 通过 HA `bambu_lab.start_filament_drying`（参数 `device_id`、`temp`、`rotate_tray`、`duration` 小时）和 `stop_filament_drying` 控制（注意 `device_id` 须取**对应 AMS 设备本身的 `device_id`**，可用 HA `/api/template` 查 `{{ device_id('sensor.<prefix>_ams_1_humidity') }}`，不要误传打印机主设备 ID）。
- **混装材质温度红线**：开烘前必须核对**该 AMS 箱内全部 4 个槽位的材质**。只要箱内混装了 PLA，烘干温度**绝不可超过 `55°C`**（按 PETG 标准的 `65°C` 烘会把同箱 PLA 烤软粘连）；若需 `65°C` 烘 PETG，必须先请用户物理取出同箱 PLA。
- **料头与滚筒旋转**：若料丝仍插在进料口未拔出，必须将 `rotate_tray` 设为 `false`（静态烘干）；仅在用户确认已退料头并卡好料盘时才开启 `rotate_tray = true`。
- **启动后复核**：调用后复核 `binary_sensor.<prefix>_ams_<N>_drying == on` 及温度上升、剩余时间生效、无 HMS 报错。

---

## 七、从 MakerWorld 下载模型流程（Orca 内置浏览器）

当用户提供 `makerworld.com.cn/models/<id>` 或 `makerworld.com/models/<id>` 链接要求直接下载 `.3mf` 并打印时，按以下流程执行：

1. **不要直接用 `curl` / `urllib` 拉取**：
   - MakerWorld 网页受 Cloudflare 反爬保护且下载 `.3mf` 需要登录态，裸 HTTP 请求会被拦截；也不要盲目依赖外接 Chrome DevTools（用户可能未开远程调试）。
2. **优先使用 Orca 内置浏览器 CLI（`orca`）复用登录态**：
   - 先用 `orca tab create --url "<model_url>" --json` 打开模型页，获取稳定的 `browserPageId`；
   - 用 `orca tab show --page <id> --json` 与 `orca snapshot --page <id>` 检查加载状态：
     - 若页面出现 Cloudflare 人机验证或未登录拦截，**严禁尝试自动破解或绕过验证**，直接提醒用户在可见的 Orca 浏览器标签页内手动通过验证/登录后再继续；
     - 若已正常加载到模型详情页，从 `snapshot` 中提取模型标题、作者说明（如组装/吹风机折弯等注意事项）、打印配置列表（层高、盘数、耗时、机型适配）及「下载 3MF」按钮对应的 element ref（如 `e327`）。
3. **下载原件并解包核查**：
   - 使用 `orca download --selector <ref> --path <project_dir>/<name>-original.3mf --page <id> --json` 将原始 `.3mf` 保存到项目目录，**保留原件不直接覆盖**；
   - 解包检查 `Metadata/project_settings.config`、`Metadata/model_settings.config`、网格 `3D/Objects/*.model` 中的 `paint_color`（多色涂装槽位编码：`4`=槽1、`8`=槽2、`0C`=槽3、`1C`=槽4、`2C`=槽5、`3C`=槽6）以及各盘预览图 `Metadata/plate_*.png`；
   - 对照本机实时 AMS 耗材余量与颜色，向用户汇报各盘零件、用色、是否带支撑及预估耗时，确认选盘与配色后再适配本机型并切片。
4. **跨机型转换 `.3mf` 注意事项（如 X1 → X2D）**：
   - **切勿直接用 `bambu-studio --load-settings` 传入未展平的系统子 JSON**（CLI 不会递归继承父模板，易导致 `change_filament_gcode` 为空、换色指令丢失）；
   - 应以本机已有完整展平的 X2D `Metadata/project_settings.config` 为底板重置工艺参数，重设耗材槽位时同步维护 `filament_colour`、`filament_multi_colour`、`filament_ids`、6 倍展开的 `filament_self_index`（`1..N` 各重复 6 次）及 `flush_volumes_matrix`（`2 × N × N`），并用真实切片与 G-code 回读确认 `M620` 冲刷和温度指令完整生效。
5. **回退路径**：
   - 若当前环境没有 `orca` CLI 或 Orca 浏览器未登录且无法现场操作，再请用户通过桌面浏览器 / Bambu Studio / Bambu Handy 手动下载 `.3mf` 并提供本地路径。
