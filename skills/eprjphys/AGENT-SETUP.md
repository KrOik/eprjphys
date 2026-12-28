# 客户端接入与验证

后端负责读板和求解，MCP 向客户端提供工具，扩展连接当前编辑器。已保存的文件可以独立分析。当前画布、面板写入和宿主 DRC 依赖扩展连接。

## 识别当前安装

`eprjphys --version` 显示当前命令对应的引擎版本，`eprjphys kit doctor` 检查环境，`eprjphys daemon status` 查询共享服务。同一发行版的扩展、引擎、Skill 和 MCP 配置按基础版本核对，开发构建可能附带 `-dev`。已能满足任务的安装可直接复用。

需要安装时可使用扩展导出的通用 `py3-none-any.whl`、用户提供的安装包或[发行版](https://github.com/KrOik/eprjphys/releases)。源码仓库的测试包位于 `.local/runs/`。将 `WHEEL_PATH` 换成本地文件路径。

```sh
uv tool install --python ">=3.11" "WHEEL_PATH"
eprjphys --version
eprjphys kit info --skill-dir
```

Windows 可通过 `winget install --id=astral-sh.uv -e` 安装 uv，重开终端后用 `uv tool dir --bin` 查命令位置。已有 Python 3.11 或更高版本也可在目标环境用 `python -m pip install "WHEEL_PATH"`。客户端加载 `--skill-dir` 所指的完整目录，保留 `SKILL.md`、`tool-contract.md`、`workflows/` 和 `layout/boards/` 等相对路径。

## 配置工具连接

| 客户端 | 生成配置 | 连接方式 |
| --- | --- | --- |
| 接受 JSON 的 MCP 客户端 | `eprjphys kit info --mcp-config stdio` | 客户端启动标准输入输出进程 |
| Codex | `eprjphys kit info --codex-config stdio` | 生成 TOML 服务配置 |
| HTTP 客户端 | 将生成命令中的 `stdio` 换成 `http` | 默认使用本机服务的 `/mcp` 端点 |

将生成的 EprjPhys 服务项合入客户端持久配置，保留其他服务和自定义设置。两种传输的精简入口都可以按名称查询参数，见[工具发现](tool-contract.md#连接和按需加载)。

共享服务未启动时，可运行 `eprjphys daemon start --host 127.0.0.1 --port 49620`。自定义端口需与生成配置、面板地址一致。已有服务不匹配时，可核对实例和版本，或选择空闲的回环端口，避免中断其他任务。

## 验证文件与在线工作区

重载客户端后，`eprjphys_kit_doctor` 和 `eprjphys_kit_tools` 可验证服务与工具发现。精简模式通过 `eprjphys_kit_read` 传 `{"name":"eprjphys_engine_metrics","arguments":{"limit":1}}` 可验证按需调用。用 `eprjphys kit info --demo-board` 返回的路径作 `board_path`，传 `include_image=false` 调用 `eprjphys_board_validate`，可验证文件解析。

在线联动需要在嘉立创 EDA 专业版的“高级 → 扩展管理器”导入并启用 `eprjphys.eext`，开启“允许外部交互”。打开目标 PCB 的“EprjPhys → 打开面板”，对照本机地址（默认 `http://127.0.0.1:49620`）与版本。`eprjphys_workbench_peers` 返回的会话可用于[选择目标文档](workflows/workbench.md#读取正确的板)。文件解析成功只说明后端能读取该文件。后台会话在线也不能证明前台面板可用。接入验证可全程只读完成。
