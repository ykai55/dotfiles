# Nextcloud 工程与文档同步

在多台电脑之间共享 3D 打印工程、原件、排雷/工艺文档、打印记录与成品照，统一归档到 Nextcloud WebDAV（默认远端目录 `/3D-Printing`）。凭据仅保存于本机私有目录（`0600`），不入 Git。

## 一、引导用户配置（任意电脑一键上手）

当用户说「帮我配一下 Nextcloud 同步」，或运行 `python3 scripts/bambu.py sync status --offline` 发现 `configured: false` 时，主动提示用户只需提供以下三项信息（即可由本 Skill 完成全部 WebDAV 路径推导、权限落盘与连通性验证）：

1. **Nextcloud 地址**：如 `https://<你的Nextcloud域名>`（脚本自动拼接 `/remote.php/dav/files/<用户名>`；也可直接给完整 WebDAV 地址）。
2. **用户名**：Nextcloud 登录用户名。
3. **密码**：强烈建议在 Nextcloud「个人设置 → 安全 → 设备与会话」为当前电脑创建专用**应用密码（App Password）**，开启两步验证时同样可用。
4. **远端根目录**（可选）：默认 `/3D-Printing`。

### 安全落盘方式（禁止把 URL / 密码写进命令行参数或输出）

- **由 Agent 代配（通过 stdin 传入，不进 argv）**：

```bash
python3 scripts/bambu.py sync setup --stdin-json <<'EOF'
{
  "url": "<Nextcloud地址>",
  "username": "<用户名>",
  "password": "<密码或应用密码>",
  "root_dir": "/3D-Printing"
}
EOF
```

- **或由用户在终端交互式配置**（密码不回显）：

```bash
python3 scripts/bambu.py sync setup
```

脚本会自动：
- 以 `chmod 600` 写入 `~/.config/opencode/secrets/bambu-sync.json` 与 `~/.config/opencode/secrets/bambu-nextcloud-password`；
- 通过 WebDAV `PROPFIND` 验证登录有效，并自动创建远端根目录（如 `/3D-Printing`）；
- 输出仅包含脱敏后的配置状态（`configured`、`username`、`root_dir`、`verified`），绝不回显私密 URL 或密码。

检查连通性：

```bash
python3 scripts/bambu.py sync status
python3 scripts/bambu.py sync status --offline   # 仅查本机是否已配
```

---

## 二、日常跨电脑工作流

### 1. 开始项目前：先查云端、避免重做或覆盖
```bash
python3 scripts/bambu.py sync list
python3 scripts/bambu.py sync pull <project_slug> --dir <本地目录>
```
- `pull` 按远端 `_bambu_manifest.json` 的 SHA-256 增量下载；若本地已有未提交修改会报 `conflicts` 并停止（返回码 1），核对后再决定合并或加 `--force` 覆盖。

### 2. 每次开打前：记录信息并同步工程与文档
在切片验收通过、准备 `upload` / `print` 之前执行：

```bash
# 1) 追加本次打印记录到 PRINT_LOG.md（自动解析切片包的盘号、耗材、耗时与 SHA-256；缺 README.md 时可顺带建信息卡）
python3 scripts/bambu.py sync log <项目目录> \
  --status pre-print \
  --gcode <已验收.gcode.3mf> \
  --plate <N> \
  --mapping <映射如2,-1,0> \
  --title '<中文项目名>' \
  --source-url '<MakerWorld或来源链接>' \
  --note '<工艺改动/排雷要点>'

# 2) 增量同步到 Nextcloud（自动附带本次验收的 .gcode.3mf 到 sliced/）
python3 scripts/bambu.py sync push <项目目录> \
  --gcode <已验收.gcode.3mf> \
  --title '<中文项目名>' \
  --source-url '<MakerWorld或来源链接>' \
  --note '<摘要>'
```

- 可先加 `--dry-run` 预览将要上传与跳过的文件。
- 默认**增量上传**（SHA-256 未变跳过），且不删除远端旧文件。

### 3. 打印完工后：补录成品照与结果
巡检确认 `finish` 并保存成品照（如 `finished.jpg`）后：

```bash
python3 scripts/bambu.py sync log <项目目录> \
  --status finished \
  --photo <项目目录/finished.jpg> \
  --note '<表面质量/公差/装配结论>'

python3 scripts/bambu.py sync push <项目目录>
```

---

## 三、默认同步范围与过滤规则

- **自动包含**：主 `.3mf`、原件 `.3mf`/`.stl`/`.step`/`.obj`/`.scad`、CAD 脚本（`.py`）、文档（`AGENTS.md` / `README.md` / `PRINT_LOG.md` / `*.md` / `*.txt`）、预览与成品图（`.png`/`.jpg`/`.webp`/`.svg`）以及通过 `--gcode` 显式指定的最终切片包。
- **自动排除**：`.venv`、`venv`、`.git`、`__pycache__`、`node_modules`、`scratch`、`tmp`、`temp`、`skill-test`、`verify`、`usr`；临时展平 JSON（`machine.json`/`process.json`/`pla.json`/`slice.json`/`result.json`）；巡检过程抓拍（`bed.jpg`、`ready.jpg`、`check-*.jpg`、`finish-check-*.jpg`）；未显式指定的散落 `*.gcode.3mf`（需要全量传时加 `--include-gcode`）。
- 如需项目级额外排除，可在项目目录放 `.bambusyncignore`（每行一条 glob 规则，`#` 开头为注释）。
- 单文件默认上限 `200 MB`（可用 `--max-file-mb` 调整）。

---

## 四、Nextcloud 远端目录结构

```text
<root_dir>/                      # 默认 /3D-Printing
├── _index.json                  # 全局项目索引（项目名、主3MF、最近更新主机与时间）
└── <project_slug>/
    ├── _bambu_manifest.json     # 增量同步与冲突校验清单（SHA-256）
    ├── README.md / AGENTS.md    # 项目信息卡、来源链接、排雷与工艺经验
    ├── PRINT_LOG.md             # 历次打印台账
    ├── <主工程>.3mf / <原件>
    ├── cad/                     # 可选：参数化脚本
    ├── sliced/                  # 通过 --gcode 归档的验收切片包
    └── finished.jpg ...         # 成品照与参考图
```

## 五、环境变量覆盖（可选）

除 `~/.config/opencode/secrets/bambu-sync.json` 外，也支持：`BAMBU_SYNC_CONFIG`、`BAMBU_NEXTCLOUD_URL`、`BAMBU_NEXTCLOUD_USER`、`BAMBU_NEXTCLOUD_PASSWORD`、`BAMBU_NEXTCLOUD_PASSWORD_FILE`、`BAMBU_NEXTCLOUD_ROOT`。切勿将密码或私密 URL 写入仓库、输出或命令历史。
