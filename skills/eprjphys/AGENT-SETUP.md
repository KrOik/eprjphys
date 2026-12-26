# 把 EprjPhys 接入当前客户端

同一发行版的扩展、通用引擎、Skill 和 MCP 配置使用相同版本号。先检查现有配置，复用可用的安装。仅修改 EprjPhys 相关项，保留其他服务和用户自定义内容。全程使用本机回环地址，不开启 `--enable-unsafe`，验收时不写板。

1. **准备安装包。** 优先用用户提供的 `.whl` 和 `eprjphys.eext`。源码仓库中的测试包在 `.local/runs/`。已有兼容引擎时跳过安装，直接检查服务状态。需要安装时优先从扩展面板导出内置 Wheel，或从[发布页](https://github.com/KrOik/eprjphys/releases)查找该引擎包。
2. **安装并启动后端。** 在包目录运行 `uv tool install --python ">=3.11" "<实际 Wheel 文件路径>"`。若 Windows 缺少 uv，用 `winget install --id=astral-sh.uv -e` 安装并重开终端。已有 Python 3.11 或更高版本 时也可以用 `python -m pip install "<实际 Wheel 文件路径>"`。请使用通用的 `py3-none-any.whl`。用 `eprjphys --version` 核对当前命令指向的版本。测试构建会显示 `-dev`，按基础版本比对。若命令未进 PATH，用 `uv tool dir --bin` 查找已安装的可执行文件。然后运行 `eprjphys kit doctor` 和 `eprjphys daemon status`。本机服务未启动时执行 `eprjphys daemon start --host 127.0.0.1 --port 49620`，再查状态。自定义端口要在后续命令和面板同步指定（面板地址标准格式为 `http://127.0.0.1:<port>`，默认 `http://127.0.0.1:49620`）。不要中断正在运行的任务。
3. **安装完整 Skill。** 用 `eprjphys kit info --skill-dir` 定位目录，按客户端支持的方式将整个目录安装为 `eprjphys`，保留 `SKILL.md`、`tool-contract.md` 和 `workflows/`。避免将临时解压目录作为永久路径。
4. **注册 MCP。** 默认用 `eprjphys kit info --mcp-config stdio` 生成 JSON。Codex 用 `eprjphys kit info --codex-config stdio` 生成 TOML。只合并同名服务到当前客户端的持久配置。只支持 HTTP 时把命令中的 `stdio` 换为 `http`，默认连接 `/mcp`，与 `stdio` 共用 8 个入口，无需添加会话头或启用工具集。`stdio` 默认按需读取参数，客户端只加载一次工具列表即可。若不能修改配置，给出适配该客户端的配置方法和重载步骤，不猜测目录。
5. **接通扩展。** 在嘉立创 EDA 专业版的“高级 → 扩展管理器”导入并启用 `eprjphys.eext`，为 EprjPhys 开启“允许外部交互”。打开 PCB，选择“EprjPhys → 打开电热与回流预检面板”，确认本机地址（默认 `http://127.0.0.1:49620`）和版本。宿主要求人工授权时只请用户完成该步。
6. **重载并验收。** 重载客户端，用原生 MCP 调用 `eprjphys_kit_doctor`、`eprjphys_kit_tools` 和 `eprjphys_workbench_peers`。动态会话用 `eprjphys_kit_read` 传 `{"name":"eprjphys_engine_metrics","arguments":{"limit":1}}` 确认按需调用可用，无需启用工具集或刷新列表。用 `eprjphys kit info --demo-board` 返回的路径作为 `board_path`，加 `include_image=false` 调用 `eprjphys_board_validate`。分别报告后端版本、Skill 位置、MCP 验证结果和在线面板状态。只看到后台会话或面板列表为空时，明确说明在线联动尚未验证。
