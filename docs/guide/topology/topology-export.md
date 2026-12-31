# 25.4 导出拓扑报告 {#拓扑数据报告导出}

> 将全板或指定专项视图的拓扑结构导出为 Markdown、CSV 或 JSON 文件，用于设计评审归档、BOM 网表核对与自动化脚本集成。

## 25.4.1 功能概述 {#功能简介}

在内置的**立创·地阔星 STM32F103C8T6 示例板**上完成 [USB1 到 U1 的定向寻路](view-pathfinding.md#操作步骤)，保留当前视图，点击右上角的 **「导出 ▾」**。同一条 USB 通路可以用 Markdown 评审、用 CSV 筛选，也可以用 JSON 核对逐跳引脚。

<!-- docs-media:begin id="topology_view_pathfinding_and_export:export_open" -->
![示例板 USB1 到 U1 查询完成后展开导出菜单](../assets/topology/dikouxing-one-export.png)
<!-- docs-media:end -->

## 25.4.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展界面** | `左侧导航栏 → 拓扑 → 顶栏右上角「导出 ▾ → Markdown / CSV / JSON」` | 工作台快捷键：`Alt+7`，完成拓扑解析后解锁可用 |
| **CLI 命令** | `eprjphys board topology <板文件> [--domain ...] [--view ...] [--out-md <路径>] [--out-csv <路径>] [--out-json <路径>]` | 单次命令可同时指定三种格式输出路径 |
| **MCP 工具** | `eprjphys_board_topology` | 返回结构化 JSON 拓扑载荷供 Agent 分析归档 |
| **HTTP 接口** | `POST /api/v1/topology/extract` | 返回完整 JSON 拓扑对象（含节点、端口、电源树、时钟树与通路） |

## 25.4.3 操作步骤 {#操作步骤}

### 25.4.3.1 按目标作用域切换拓扑视图 {#按目标作用域切换拓扑视图}

1. 进入「通路寻路」，将起点设为 `USB1`、终点设为 `U1`，最多选 `4` 跳，返回条数设为 `10`，不勾选「包含电源」。
2. 点击「查找通路」，确认右侧出现 `USB1 → U1`，详情中列出并联元件 `R11`。
3. 保持当前视图，点击右上角 **「导出 ▾」**。每选一次格式会下载一个文件，要保存三种格式就分别打开菜单选择三次。

<!-- docs-media:begin id="topology_view_pathfinding_and_export:export_menu" -->
![导出菜单中的 Markdown、CSV 和 JSON 格式选项](../assets/topology/dikouxing-menu-detail.png)
<!-- docs-media:end -->

### 25.4.3.2 选择目标格式导出本地文件 {#选择目标格式导出本地文件}

| 下载文件 | 打开后如何核对 |
| --- | --- |
| `board_topology.md` | 找到「寻路结果」，核对 `USB1 → U1` 共 3 颗器件、串联 0 颗、并联 1 颗。报告还保留全板摘要与数据通路。 |
| `board_topology.csv` | 按 `chain` 筛选 `USB1 → U1`，检查 `nets` 中的两条 USB 数据线与 `shunt_refs` 中的 `R11`。表中也包含其他通路及连接边，按 `path_id` 区分记录。 |
| `board_topology.json` | 在 `query_paths` 中查找 `node_chain` 为 `["USB1", "U1"]` 的记录，展开 `hops` 查看逐跳网络和引脚对。 |

### 25.4.3.3 批量导出报告 {#使用-cli-命令行批量导出多格式拓扑报告}

在持续集成流水线或本地批处理终端中，可通过单条 CLI 命令同时输出三种格式的报告文件：

```powershell
# 查询 USB1 到 U1 的通路并同时写出 Markdown、CSV 与 JSON 报告
eprjphys board topology eprjphys_demo.epro2 --from-ref USB1 --to-ref U1 --max-hops 4 --limit 10 --out-md topo.md --out-csv topo.csv --out-json topo.json

```

## 25.4.4 参数说明 {#参数与界面说明}

### 25.4.4.1 三种导出格式内容与适用场景对照 {#三种导出格式内容与适用场景对照}

| 导出格式 | 文件扩展名 | 核心包含字段 | 典型适用场景 |
| --- | --- | --- | --- |
| **Markdown** | `.md` | 工程名、数据来源、核心统计、电源轨层级表、数据通路与串并联位号摘要 | 嵌入硬件设计评审纪要、Git PR 描述或架构说明文档 |
| **CSV** | `.csv` | 按视图扁平化的行记录（器件位号/类目/立创编号，或链路起点/终点/网络/串并联位号） | 导入 Excel / 表格工具做接口逐项打勾签核与 BOM 交叉校验 |
| **JSON** | `.json` | `nodes`、`edges`、`power_tree`、`clock_tree`、`data_paths`、`query_paths`、`parse_warnings` 等完整树 | Python 自动化检查脚本、自定义网表比对与第三方 PLM 归档 |

### 25.4.4.2 视图状态与导出数据集映射关系 {#视图状态与导出数据集映射关系}

| 当前激活顶栏视图 | 导出的数据范围 |
| --- | --- |
| **全板总览** | 整板核心器件 + 全部电源轨 + 全部数据流级联通路 + 全部时钟分支 |
| **电源树** | 电源域关联器件 + 分级电源轨列表（含电感/磁珠、保护、去耦、负载清单） |
| **数据流级联** | 数据域关联器件 + 端到端数据通路列表（含逐跳网络与串并联元件） |
| **时钟与晶振** | 时钟源与受控芯片 + 时钟分支列表（含时钟网络、负载电容、阻尼电阻） |
| **通路寻路** | 已执行的查询结果和全板上下文，仅读取候选通路时使用 JSON 的 `query_paths` |

## 25.4.5 结果解读 {#结果解读与导出联动}

- **隐式水印配置联动**：当在 [导出隐式水印配置](../rules/telemetry-and-watermark.md) 中启用了导出水印策略时，导出的结构化报告会按全局合规配置附带相应的溯源元信息标识。
- **结果分析与配置建议**：
  - **原理图冻结基线留存**：在原理图评审冻结与转入 PCB 布局前，建议在「全板总览」下导出一份 `Markdown` 与 `JSON` 拓扑报告存入版本库，作为后续 [BOM 与网表差异对比](../review/tab-bom-netlist.md) 的架构参考基线；
  - **核查 JSON / Markdown 末尾解析告警**：导出的JSON 中的 `parse_warnings` 列出解析提示；若报告中记录了未识别供电来源或孤立功能引脚，建议在投板预检前对照原理图逐条复核确认。

## 25.4.6 常见问题 {#注意事项与常见问题}

> [!NOTE]
> 顶栏 **「导出 ▾」** 按钮在尚未执行拓扑解析或切换板卡使旧拓扑缓存失效后处于禁用状态；点击 **「解析板级拓扑」**（或 **「重新解析」**）加载完成后即可恢复可用。

> [!TIP]
> 使用 Excel 直接双击打开导出的 UTF-8 编码 `.csv` 文件时，中文类目名称均可正常识别显示；若在旧版表格软件中查看，可在数据导入向导中指定编码为 `UTF-8`。

<details>
<summary>Q1：在画布底栏取消勾选了「电源」复选框后，在「全板总览」点击导出是否还会包含电源轨数据？</summary>

「导出 ▾」的作用域由顶栏当前选中的 **视图模式**（全板总览 / 电源树 / 数据流级联 / 时钟与晶振 / 通路寻路）与顶栏「穿透串联无源」状态决定；如需仅导出数据域而不含电源轨，请先将顶栏视图切换至 **「数据流级联」** 后再点击导出。
</details>

<details>
<summary>Q2：CLI 导出时 `--view` 参数有哪些可选子表？</summary>

CLI 的 `--view` 参数支持 `devices`（核心器件目录）、`rails`（分级电源轨）、`clocks`（时钟分支）、`edges`（连接边明细）与 `paths`（级联通路/寻路结果），适合将特定维度单独输出为单张整洁的 CSV 表格。
</details>

---

## 25.4.7 相关教程 {#相关教程}

- [24.1 拓扑画布](overview-and-canvas.md)
- [24.5 定向寻路](view-pathfinding.md)
- [25.2 检索器件](device-directory.md)
- [12.2 导出水印](../rules/telemetry-and-watermark.md)
- [33.1 命令行参考](../automation/cli-reference.md)
