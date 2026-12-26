# 33.2 接入 MCP {#mcp-服务接入配置}

> 生成标准 JSON 或 Codex TOML 格式的 MCP 服务配置，启用按需动态工具集发现，并在只读试算、大结果分片读取与授权写板之间管理会话安全边界。

## 33.2.1 功能概述 {#功能简介}

**MCP 服务接入** 支持将 EprjPhys 的物理场求解、板级拓扑、硬件签核与受控改板能力以官方 **MCP v2** 协议暴露给 Claude Code、Codex、Cursor 及各类兼容 MCP 客户端：

- **一键配置生成**：通过 `eprjphys kit info` 直接向标准输出打印纯净的通用 JSON 或 Codex TOML 配置片段，默认通过轻量 `stdio` 隧道复用本机常驻守护进程；
- **四种连接形态与动态工具集**：支持 `stdio` / Streamable HTTP 动态工具集（`/mcp/dynamic`）、静态全量工具清单（`/mcp/static`）、离线三探针精简配置（`/mcp/pcb-probes`）以及无守护进程独立模式（`standalone`）；
- **只读优先与句柄一致性保护**：默认保持 `dry_run=true` 只读试算，通过 `board_ref` 与 `board_token` 追踪板卡快照一致性，并提供超长结果 JSON Pointer 分片读取机制。

![本地计算引擎状态窗口中的 MCP 活跃连接计数与服务地址](../assets/automation/cli-mcp-and-faq-step-action.png)

> 图中展示本机守护进程并发承载扩展面板、MCP 会话与 CLI 调用的运行状态指标。

## 33.2.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **Skill 指导目录查询** | `eprjphys kit info --skill-dir` | 输出内置 Skill 文档路径（含 `SKILL.md` 与 `tool-contract.md`） |
| **通用 MCP JSON 配置生成** | `eprjphys kit info --mcp-config stdio` | 生成 Claude Desktop / Claude Code / Cursor 等通用 JSON 配置 |
| **Codex TOML 配置生成** | `eprjphys kit info --codex-config stdio` | 生成适配 OpenAI Codex 客户端的 TOML 配置段落 |
| **MCP 服务直启命令** | `eprjphys mcp stdio` · `eprjphys mcp standalone` · `eprjphys mcp serve-http` | 启动守护进程隧道、独立进程会话或前台 Streamable HTTP 服务 |

## 33.2.3 操作步骤 {#操作步骤}

### 33.2.3.1 生成并合并客户端 MCP 配置 {#生成并合并客户端-mcp-配置}

1. 在终端运行 `eprjphys kit info --skill-dir` 定位内置 Skill 目录，按客户端规范加载配套 Skill 文档。
2. 按客户端配置文件格式执行以下两条命令之一（标准输出仅包含纯配置文本）：

```powershell
# 生成通用 JSON 格式 MCP 配置（共享本机守护进程）
eprjphys kit info --mcp-config stdio

# 生成 Codex TOML 格式 MCP 配置
eprjphys kit info --codex-config stdio

# 仅支持 HTTP 时，选用以下任一命令
eprjphys kit info --mcp-config http
eprjphys kit info --codex-config http
```

3. 将输出的 `eprjphys` 服务条目合并至客户端现有的 MCP 配置文件中（保留其他已有 MCP 服务），重载客户端完成连接。若本机守护进程使用了自定义端口（如 `49621`），在 `daemon start`、`daemon status` 与配置生成命令中同步附加 `--port 49621`。

### 33.2.3.2 检索与按需调用工具 {#发现与按需启用动态工具集}

**HTTP 默认使用 8 个入口。** `server.json`、扩展和配置生成器都指向 `http://127.0.0.1:49620/mcp`。默认无需私有会话头、启用工具集或刷新清单。需要全量目录时使用 `/mcp/static`，或运行 `eprjphys kit info --mcp-config http --dynamic-toolsets false`。`mcp serve-http --dynamic-toolsets false` 还能把 `/mcp` 切换为全量模式。

**HTTP 与 stdio 共用按需调用方式。** 其中 6 个基础工具可直接使用，另外两个入口分别列出只读工具和可能产生副作用的工具的名称。客户端即使只读取一次 `tools/list`，也能按需获取参数并完成调用。

1. 知道目标名称时可直接选择入口。也可向 `eprjphys_kit_tools` 传 `{"query":"压降"}`，按候选的 `call_via` 选择入口。单个按需候选在长度允许时附带参数说明 `input_schema`，检索本身不执行任务。
2. 仅传 `name` 可以查看参数。例如给 `eprjphys_kit_read` 传 `{"name":"eprjphys_power_solve"}`。
3. 调用时同时传 `name` 和 `arguments`。例如，向 `eprjphys_kit_read` 传 `{"name":"eprjphys_engine_metrics","arguments":{"limit":1}}` 可查询引擎指标。无参数调用也要显式传 `arguments: {}`。写入或导出使用 `eprjphys_kit_write`，须先取得对应授权。
若旧版配置仅显示 3 个只读探针工具，移除配置中的显式 `--profile pcb-probes` 参数或重新运行 `eprjphys kit info --mcp-config stdio` 即可恢复标准动态工具集。

工具清单在运行期间固定。旧客户端应移除启用、禁用和重置工具组的请求。检索时只需传 `query`。

#### 布局工具的读写边界

安装时保留 Skill 下完整的 `layout/`、`layout/boards/` 和 `workflows/`。动态会话通过 `eprjphys_kit_read` 调用下列只读工具。只传 `name` 可查看具体参数，执行时再传 `arguments`。

| 工具 | 使用方法 |
| --- | --- |
| `eprjphys_board_patterns` | 指定板查找拓扑候选。加 `recipe_path` 绑定端点、多通道连接或重复摆位，传 `before_board_path` 比较同一份连接配方。差分区间使用 `cases[].planner` 调用插件。 |
| `eprjphys_board_placement_options` | 传双焊盘器件的 `ref`，按需传 `center_mm` 和 `pairs`。比较四种相对转角，检查锁定与障碍。 |
| `eprjphys_board_route_style` | 传 `limit` 限定显示行数。传 `before_board_path` 对照同一电路的早版 PCB，检查几何改善是否引入断网。 |
| `eprjphys_board_layout_audit` | `baseline` 与 `candidates` 指向同工况审查报告。`drc_counts` 按时间顺序传相同规则下的实际错误数，仅供修复建议使用。 |

获准生成新工程文件时，通过 `eprjphys_kit_write` 选择 `eprjphys_board_layout_copy`。传入服务端的 `board_path`、`plan_path` 和允许输出目录中的新 `output_path`。输入文件实际哈希需与计划匹配。副本中的 DFM 错误会在 `local_review` 报告，文件生成成功仍需独立签核。参见[离线副本示例](./cli-reference.md#复用连接模式与生成离线副本)。

### 33.2.3.3 执行只读试算与大结果分片读取 {#执行只读试算与大结果分片读取}

1. **读板与只读虚拟试算**：
   - 调用 `eprjphys_board_validate` 传入 `{"board_path":"daplink.epro2"}` 获取板卡快照句柄 `board_ref`，配合 `eprjphys_intent_read` 核对负载与环境温度工况；
   - 调用 `eprjphys_power_solve` 定位候选网络与铜层对象，使用 `eprjphys_patch_propose` 生成修改提案，并向 `eprjphys_patch_preview` 提交候选 `patch_refs`（多动作组合寻优启用 `config.joint_synthesis`），全程保持 `dry_run=true`。
2. **超长结果按需分片读取**：
   - 单次返回结果超过 `24,000` 个字符时，先查阅顶层摘要字段；
   - 支持 MCP Resource 的客户端可在 `resource_uri` 后追加 `/slice/findings/0` 等 JSON Pointer 路径读取局部子树，或从 `first_chunk_uri`（`/chunk/0/4096`）按 `next_uri` 分段拉取（每段上限 `8,192` 个 Unicode 字符）；
   - 仅支持 Tool 调用的客户端可调用 `eprjphys_kit_artifact`，传入 `artifact_id` 与 `pointer`（如 `/findings/0`），超长字段通过 `offset` / `next_offset` 续读。

### 33.2.3.4 执行授权写板与结果核验 {#执行授权写板与结果核验}

1. **确认写板授权**。工具可见不代表已获写入授权。`eprjphys_patch_propose` 与 `eprjphys_patch_stitch` 固定为只读工具。经工程师审核确认需写入本地单板时，精简模式可通过 `eprjphys_kit_write` 调用 `eprjphys_patch_apply_proposal`（设 `dry_run=false`）或 `eprjphys_patch_apply_stitch`（设 `apply=true`）。在线工作台布线与等长写入需携带 `eprjphys_workbench_sync`（`response_detail=standard`）返回的最新 `board_token`、`board_ref` 与有序 `patch_refs`。
2. **改后重算对比**：版图保存后，调用 `eprjphys_patch_compare` 比对单轨预测差值与重算实测值，再调用 `eprjphys_board_diff`（传入 `before_board_path` / `after_board_path` 或 `before_board_ref` / `after_board_ref`）核查其余网络无附带退化。

### 33.2.3.5 用 CLI 复算 MCP 的结果 {#cli-replay}

推荐将 MCP 与 CLI 配合使用。安装[本地求解器](../getting-started/engine-setup.md)后，先用 `eprjphys kit doctor` 检查命令行环境，再按本节开头的步骤接入 MCP。

可以先这样问助手：

> 只读检查我指定的已保存 PCB。列出这条电源网上的供电和负载焊盘，给出位号和引脚号。等我确认表笔落点、电流和铜温后，用 eprjphys_power_resistance 算两点间的压降，并给我参数相同的 CLI 命令。不要改板。

下面是一对焊盘、单一负载的命令示例。请把文件名、端点、电流和铜温换成自己的记录。这里的参数仅用于演示命令格式。

```powershell
eprjphys power resistance board.epro2 --pair J1.1 U2.1 --current-a 0.5 --temp-c 25 --dx-mm 0.15 --check-dx-mm 0.10 --pretty
```

把命令、引擎版本、PCB 版本和输出保存在一起。两次结果对不上时，先核对助手读的是哪份文件，再看焊盘和参数。MCP 与 CLI 共用求解内核，两边算得一致只能说明这次复算成功。要知道和实板差多少，还得[对照实板测量结果](../getting-started/demo-accuracy.md)。

## 33.2.4 参数说明 {#参数与界面说明}

### 33.2.4.1 四种 MCP 会话模式与端点对照 {#四种-mcp-会话模式与端点对照}

| 接入场景 | 配置生成附加参数 | 对应传输或 HTTP 端点 |
| --- | --- | --- |
| **按需加载工具** | `http` 或 `stdio` | HTTP 默认 `/mcp`，首次列出 8 个入口 |
| **全量目录** | `http --dynamic-toolsets false` 或 `stdio --dynamic-toolsets false` | `/mcp/static` |
| **离线轻量只读探针会话** | 追加 `--profile pcb-probes` | 固定三项只读探针端点 `/mcp/pcb-probes` |
| **单进程离线独立运行** | 将 `stdio` 替换为 `standalone` | 独立子进程直连（无需传主机与端口参数） |

### 33.2.4.2 会话头与句柄状态码说明 {#会话头与句柄状态码说明}

| 标识 / 状态码 | 含义与处置方式 |
| --- | --- |
| **`Mcp-Session-Id`** | 旧版协议由 SDK 管理标准会话。工具检索与调用无需私有会话头 |
| **`DAEMON_CONFIG_MISMATCH`** | 客户端请求参数与当前运行中守护进程实例启动模式不一致；先运行 `eprjphys daemon status` 核查，需隔离权限时在另一空闲端口另启实例 |
| **`HANDLE_CONFLICT`** | 板文件已在外部更新、缓存过期或服务重启，原 `board_ref` / `patch_refs` 已失效；按原文件路径重新调用 `eprjphys_board_validate`（或 `eprjphys_workbench_sync`）获取新快照句柄后重新规划 |
| **`unchanged_board_snapshot`** | `eprjphys_board_diff` 检测到前后两个输入快照内容完全一致，提示当前尚未写入实质版图改动 |

## 33.2.5 结果解读 {#结果解读与导出联动}

- **分工协同边界**：AI 模型负责整理工况假设、检索候选补丁并归纳多指标权衡；EprjPhys 求解器负责精确几何校验与物理场数值复算；工程师在嘉立创 EDA 中审定设计变更、核对原理图与物料采购信息并运行原生 DRC。虚拟试算界面联动参见 [改板方案虚拟试算](../physics/whatif-preview.md)。
- **结果分析与配置建议**：
  - **严格区分不同工况的对比报告**：对比前后两次 `eprjphys_power_solve` 或 `eprjphys_board_diff` 数据时，若负载电流、激励端口、叠层参数、环境温度或器件模型来源不同，建议分表独立呈现，不作跨工况直接差值合并。
  - **操作状态不明时先回读核实**：在线工作台执行布线或写板事务遇到超时或中断时，先调用 `eprjphys_workbench_sync` 或 `eprjphys_board_validate` 回读当前板卡状态核实变更是否已落盘，避免对同一坐标重复提交写操作。

## 33.2.6 常见问题 {#注意事项与常见问题}

> [!WARNING]
> 受控底层诊断工具 `eprjphys_unsafe_run_solver` 与 `eprjphys_unsafe_check_eda_api` 默认隐藏，仅在守护进程服务端显式配置 `--enable-unsafe` 并通过调用策略校验时才对受控会话开放；动态与静态客户端共用同一端口时，该权限开关始终由服务端统一管控。

<details>
<summary><strong>Q：直连 HTTP MCP 时多个不同客户端能否共用同一份生成的配置文件？</strong></summary>

可以。默认的 `/mcp`、固定精简的 `/mcp/dynamic` 和全量的 `/mcp/static` 都可以共用连接配置。旧配置中用于工具组的私有头可删除。

[MCP 2026-07-28 的 Streamable HTTP 规范](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)采用逐请求元数据。MCP SDK 会根据请求填写协议版本、`Mcp-Method` 以及调用工具或读取资源时的 `Mcp-Name`，无需把这些值写死在配置中。仅带标准头访问默认配置的地址 `/mcp` 或 `/mcp/dynamic` 时，服务也会返回[固定的工具清单](https://modelcontextprotocol.io/specification/2026-07-28/server/tools)。[旧版握手协议](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)仍由 SDK 管理 `Mcp-Session-Id`。
</details>

<details>
<summary><strong>Q：切换活动 PCB 标签页或手动拖动过走线后，之前生成的 `patch_refs` 还能直接应用吗？</strong></summary>

板卡几何或 BOM 发生任何变动后旧快照句柄即失效。请先重新运行 `eprjphys_workbench_sync`（在线）或 `eprjphys_board_validate`（本地文件），基于最新快照重新运行规划工具获取新一批 `patch_refs`。
</details>

---

## 33.2.7 相关教程 {#相关教程}

- [AI 模型协同、结构化字段与通信进程架构说明](../agent-mcp-architecture.md)
- [33.1 命令行参考](cli-reference.md)
- [33.3 编排宏计划](dag-macro-runner.md)
- [33.4 HTTP 接口](http-bridge-api.md)
- [33.5 可执行入口](executables.md)
- [34.1 环境自检](troubleshooting-faq.md)
