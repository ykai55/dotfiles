---
name: bambu-lan
version: 1.1.0
description: "端到端操作局域网开发者模式下的拓竹（Bambu Lab）3D 打印机与 MakerWorld 模型：用 Orca 浏览器打开 MakerWorld 链接读取详情/评论并下载 .3mf、拆包分析耗材与支撑、通过 Home Assistant MCP 查实时状态/AMS 料盘/摄像头截图并控制打印，以及调用本 skill 内置脚本完成本地切片与 FTPS 上传。当用户发来 MakerWorld 链接、询问 3D 打印进度、检查炒面/翘边、切片上传模型或控制打印机时使用。"
---

# bambu-lan

端到端处理 **MakerWorld 模型获取 → `.3mf` 拆包分析 → Home Assistant 监控/控制 → 本地切片与 FTPS 上传**（适用于开启 LAN Only + Developer Mode 的拓竹打印机）。

## 架构分工

- **MakerWorld 浏览与下载 `.3mf`**：走本机 **Orca 浏览器 CLI（`orca`）**。MakerWorld 国际站与国内站均启用 Cloudflare 挑战，直接 `webfetch` / `curl` 会返回 `403`。
- **监控、AMS 料盘查询、摄像头抓图、控制与触发打印**：统一走 `home_assistant` MCP（避免与 Home Assistant 争抢打印机的 MQTT/摄像头连接）。
- **本地切片与短连接 FTPS 上传**：调用本 skill 自带脚本 `scripts/bambu_lan.py`（不占用全局 `PATH`），传完即断。
- **`.3mf` 多盘工程修改与排盘规范**：配合 `bambu-studio-3mf` skill 执行。
- **私有配置与密钥隔离**：打印机 IP、Access Code、`ha-mcp` URL 等均存放在 `~/.config/opencode/secrets/`（权限 `600`），严禁写入 Git 仓库或输出明文密钥。

## 获取当前机器的打印机标识

先运行内置脚本：

```bash
python3 ~/.config/opencode/skills/bambu-lan/scripts/bambu_lan.py info
```

返回当前机器私有配置中的非敏感元信息（`name`、`ha_device_id`、`ha_entity_prefix`、`access_code_configured`）。若未配置，则用 `home_assistant` MCP 的 `ha_search` 搜索打印机设备与实体。

---

## 工作流一：从 MakerWorld 链接分析并下载模型（经由 Orca 浏览器）

收到 `makerworld.com` 或 `makerworld.com.cn` 模型链接时，**不要用 `webfetch`/`curl` 硬抓**，直接用 Orca 浏览器：

1. **打开页面并记录 `browserPageId`**：
   ```bash
   orca tab create --url "<makerworld-url>" --json
   ```
   等待页面加载完成后，用 `--page <browserPageId>` 复用到后续命令。
2. **读取模型详情、打印配置与评论区避坑**：
   - 用 `orca eval --page <id> --expression "document.body.innerText"` 读取简介、配件/外购件说明、打印配置摘要（层高/盘数/耗时/耗材用量）及评论区返图反馈。
   - 如需色号，可用 `orca eval` 读取耗材色块的 `getComputedStyle(el).backgroundColor`（但最准确的颜色以拆包 `.3mf` 为准）。
3. **下载 `.3mf` 模型文件**：
   - 用 `orca snapshot --page <id>` 定位「在 Bambu Studio 中打开」旁的下拉箭头或直接定位「下载 3MF」元素，用 `orca click` 触发下载（默认落盘到 `~/Downloads/`）。
   - 若页面提示「请登录后下载模型」，说明 Orca 浏览器 `default` profile 尚未登录：提示用户在已打开的 Orca 浏览器标签页右上角登录一次拓竹账号（登录态会持久保存，后续无需重复登录），待用户确认后再点下载。
4. **拆包分析 `.3mf` 并对照实时 AMS 耗材**：
   - `.3mf` 为 ZIP 包，重点解析 `Metadata/project_settings.config`（机型、层高、线宽、`wall_generator`、支撑设置、`filament_colour`、`different_settings_to_system`）与 `Metadata/model_settings.config`（各盘零件数、名称、所用耗材槽位）。
   - 通过 `home_assistant` MCP 读取当前打印机各 AMS 料盘和外挂料架的实时材质/色号/余量，对照模型需求指出缺失颜色、支撑痛点（如双喷嘴机型可用异料 PETG 支撑界面）和改配方案。

---

## 工作流二：查进度与看摄像头画面（检查炒面/翘边/热床状态）

1. 通过 `home_assistant` MCP 的 `ha_get_state` 读取关键实体（`<prefix>` 取自 `ha_entity_prefix`）：
   - 进度：`sensor.<prefix>_print_status`、`sensor.<prefix>_print_progress`、`sensor.<prefix>_current_layer`、`sensor.<prefix>_total_layer_count`、`sensor.<prefix>_remaining_time`、`sensor.<prefix>_task_name`
   - 温度与错误：`sensor.<prefix>_bed_temperature`、`sensor.<prefix>_nozzle_temperature`（双喷嘴机型同时查 `left_nozzle_temperature` / `right_nozzle_temperature`）、`binary_sensor.<prefix>_hms_errors`、`binary_sensor.<prefix>_print_error`
2. 通过 `home_assistant` MCP 的 `ha_get_camera_image` 抓取 `camera.<prefix>_camera` 实时画面，结合视觉检查打印质量或确认热床是否已清空。

---

## 工作流三：本地切片、FTPS 上传并发起打印（必须有安全确认）

1. **先查状态与存储**：确认打印机空闲，且 `sensor.<prefix>_sd_card_status` 存储可用（非 `missing`）。
2. **本地切片**：
   ```bash
   python3 ~/.config/opencode/skills/bambu-lan/scripts/bambu_lan.py slice <model.3mf|stl> \
     --output-dir <dir> --output-name <name.gcode.3mf>
   ```
3. **短连接 FTPS 上传**：
   ```bash
   python3 ~/.config/opencode/skills/bambu-lan/scripts/bambu_lan.py upload <name.gcode.3mf>
   python3 ~/.config/opencode/skills/bambu-lan/scripts/bambu_lan.py ls
   ```
4. **物理安全确认（不可跳过）**：
   - 先用 `ha_get_camera_image` 抓一张热床实拍图发给用户；
   - 汇报即将打印的文件名、耗时与耗材，**必须等用户明确确认热床已清空且同意开打后**，再调用 `home_assistant` MCP 的 `ha_call_service(domain="bambu_lab", service="print_project_file", ...)`。

---

## 工作流四：控制与干预打印

- **仓灯 / 风扇 / 速度 / 开关**：通过 `home_assistant` MCP 的 `ha_call_service` 操作对应实体。
- **停止（取消）打印 / 修改高温目标**：高风险操作，未获用户明确指令前先确认再执行。

---

## 本地私有配置格式（仅存本机，勿入库）

`~/.config/opencode/secrets/bambu-printer.json`（`chmod 600`）：

```json
{
  "name": "MyBambu",
  "ip": "192.168.x.x",
  "ftps_port": 990,
  "access_code_file": "~/.config/opencode/secrets/bambu-access-code",
  "ha_device_id": "<home-assistant-device-id>",
  "ha_entity_prefix": "<entity-prefix>"
}
```
