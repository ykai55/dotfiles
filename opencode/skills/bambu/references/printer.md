# 设备连接与控制

直接运行 `python3 scripts/bambu.py <命令>`。通过本机私有 URL 连接 HA MCP，按配置的实体前缀一次读取状态。输出 JSON；控制默认仅预览。脚本没有参数时用 `--help` 查用法。

```bash
python3 scripts/bambu.py progress
python3 scripts/bambu.py camera
```

| 只读命令 | 内容 |
|---|---|
| `progress` | 任务名、开始时间、进度、层数、余时及单位、实际映射 |
| `temperature` | 双喷嘴、热床和腔体实测及目标温度 |
| `errors` | 在线、HMS、打印错误 |
| `ams` / `drying` | 耗材、外置料架、喷嘴连接 / 温湿度和烘干余时 |
| `status` | 综合上述信息和存储、风扇、灯光、速度 |
| `camera [--out <新文件.jpg>]` | 返回 JPEG 路径，用文件读取工具实际查看，按需展示；用完清理临时图片 |
| `doctor` | MCP、设备身份、摄像头实体、存储和证书固定配置；不测试上传 |

---
## 控制与干预打印

- `light on|off`、`fan part|exhaust|left_aux|right_aux <0..100>`、`speed silent|standard|sport|ludicrous`。核对当前任务和影响，未经授权不得改动。高温目标另行确认。**仓灯策略**：非打印（空闲）状态下临时开灯拍照后应顺手关闭；**打印期间（`prepare`/`running`）须保持仓灯常开**（保障打印机自带 AI 检测功能正常照明），待打印完工（`finish`）拍完最终成品照后再关闭。
- `pause|resume|stop --task '<任务全名>' --started '<start_time>'`。从 `progress` 获取实际任务身份，巡检时使用原先记录的身份；取消还须明确授权并传 `--confirm-stop`。
- 核实预览后加 `--execute` 单次发送。`submitted` 仅表示 HA 已接受请求，核对 `readback` 确认生效；有延迟时重新查询。避免把外部任务名拼入 shell，确保参数正确转义。

---

## 本地私有配置格式（仅存本机，勿入库）

`~/.config/opencode/secrets/bambu-printer.json`（`chmod 600`）：

默认从同目录 `ha-mcp-url` 读取完整私密 MCP HTTP 地址，可通过 `ha_mcp_url_file` 指定其他文件。不要把 URL 写进命令行。`python3 scripts/bambu.py info` 返回本地连接配置；`ls` 仅用于 FTPS 目录检查。实体前缀缺失或命名不匹配时通过 HA MCP `ha_search` 排查，勿猜设备。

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
