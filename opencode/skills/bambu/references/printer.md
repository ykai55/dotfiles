# 设备连接与控制

先运行内置脚本：

```bash
python3 scripts/bambu_lan.py info
```

返回本机配置的名称、IP、端口、HA 设备 ID、实体前缀和访问码配置标志。该标志不证明登录成功。未配置时用 HA MCP 的 `ha_search` 发现设备与实体，多设备时确认目标。`python3 scripts/bambu_lan.py ls` 仅用于授权的 FTPS 连通性和目录检查；空目录不证明可写。

---
## 查进度与摄像头

1. 通过 `home_assistant` MCP 的 `ha_get_state` 读取关键实体（`<prefix>` 取自 `ha_entity_prefix`）：
   - 进度：`sensor.<prefix>_print_status`、`sensor.<prefix>_print_progress`、`sensor.<prefix>_current_layer`、`sensor.<prefix>_total_layer_count`、`sensor.<prefix>_remaining_time`、`sensor.<prefix>_task_name`
   - 温度与错误：`sensor.<prefix>_bed_temperature`、`sensor.<prefix>_nozzle_temperature`（双喷嘴机型同时查 `left_nozzle_temperature` / `right_nozzle_temperature`）、`binary_sensor.<prefix>_hms_errors`、`binary_sensor.<prefix>_print_error`
2. 通过 `home_assistant` MCP 的 `ha_get_camera_image` 抓取 `camera.<prefix>_camera` 实时画面，结合视觉检查打印质量或确认热床是否已清空。

---

## 控制与干预打印

- **仓灯 / 风扇 / 速度 / 开关**：通过 `home_assistant` MCP 的 `ha_call_service` 操作对应实体。
- **停止（取消）打印 / 修改高温目标**：高风险操作，未获用户明确指令前先确认再执行。

---

## 本地私有配置格式（仅存本机，勿入库）

`~/.config/opencode/secrets/bambu-printer.json`（`chmod 600`）：

```json
{
  "name": "MyBambu",
  "ip": "<printer-ip>",
  "ftps_port": 990,
  "access_code_file": "~/.config/opencode/secrets/bambu-access-code",
  "ha_device_id": "<home-assistant-device-id>",
  "ha_entity_prefix": "<entity-prefix>"
}
```

仅在可信局域网的开发者模式下使用 FTPS。优先通过可信渠道独立确认设备证书的 SHA-256，填入 `ftps_cert_sha256`；不匹配时脚本在登录前退出，禁止自动接受新证书。未配置时为兼容自签名设备只加密、不验证身份，会输出警告。不要在不可信网络上使用未固定证书的连接。
