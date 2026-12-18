# 料盘与烘干

通过 HA MCP 查所有 AMS 和外挂料架，记录每个槽的 `empty`、`unknown`、`type`、`filament_id`、`color`、`remaining_weight_g`、`remain_enabled`、`active` 以及实际喷嘴连接。自定义 ID 查 `filament.md`。按材质、具体预设、可达喷嘴、颜色、余量和换料损耗依次筛选。余量不可信时请用户核实，不直接把百分比当克数。替色或变更材质先确认。

设置盘位前先确认真实装料、设备空闲和用户授权，查询已安装集成的服务定义。保留原值以便恢复。按服务要求传正确设备、槽位、预设 ID、颜色与温度范围，回读核对。RFID 自动识别料盘避免强制覆盖；不支持写入时说明限制。

## 远程烘干

- 先确认用户要求、箱号、材料及料盘耐温、供电与当前设备是否允许烘干。未知材质或状态时停止。按最低耐温限制和厂家建议取值。
- 通过 HA MCP 调用 `bambu_lab.start_filament_drying`（参数 `device_id`、`temp`、`rotate_tray`、`duration` 小时）和 `stop_filament_drying`。用 `ha_eval_template` 查 `{{ device_id('sensor.<prefix>_ams_1_humidity') }}` 或从设备注册表核实，使用对应 AMS 的设备 ID。
- **混装材质温度红线**：开烘前必须核对**该 AMS 箱内全部 4 个槽位的材质**。只要箱内混装了 PLA，烘干温度**绝不可超过 `55°C`**（按 PETG 标准的 `65°C` 烘会把同箱 PLA 烤软粘连）；若需 `65°C` 烘 PETG，必须先请用户物理取出同箱 PLA。
- **料头与滚筒旋转**：若料丝仍插在进料口未拔出，必须将 `rotate_tray` 设为 `false`（静态烘干）；仅在用户确认已退料头并卡好料盘时才开启 `rotate_tray = true`。
- **启动后复核**：调用后复核 `binary_sensor.<prefix>_ams_<N>_drying == on` 及温度上升、剩余时间生效、无 HMS 报错。
