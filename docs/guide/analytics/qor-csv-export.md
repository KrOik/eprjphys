# 32.3 导出趋势数据 {#质量趋势数据导出}

> 在质量趋势工作空间中刷新硬件版本库质量台账，将多版本物理与签核指标序列导出为标准 UTF-8 `eprjphys_qor_trends.csv` 文件，或通过 CLI 读取原始 JSON 台账数据。

## 32.3.1 功能概述 {#功能简介}

**质量趋势数据导出** 用于将 `.eprjphys/` 硬件版本库中累积的跨版本质量结果（QoR）输出为结构化表格文件，便于在 Excel、Python 或 BI 报表中执行多板卡横向对比与阶段质量复盘：

- **台账同步刷新**：支持在外部 CLI 或 CI 完成新签核后，通过顶部工具条 **「刷新」** 按钮同步拉取最新 `ledger.jsonl` 台账记录；
- **标准 UTF-8 CSV 导出**：点击 **「导出 CSV」** 生成 `eprjphys_qor_trends.csv`，包含 8 列固定版本与工况元数据列以及动态扩展的全量指标数值列；
- **合并去重与原始批次双模式导出**：导出逻辑与页面顶部的 **「按版本合并」** 开关保持一致，支持按提交版本导出唯一最新值或导出历次原始运行批次。

<!-- docs-media:begin id="analytics_qor_trends_and_compare:export_toolbar" -->
![质量趋势工作空间顶部工具条刷新与导出 CSV 按钮特写](../assets/analytics/ab-compare-and-export-step-action.png)
<!-- docs-media:end -->

> 图中特写标出：`①` 当前已记录版本数副标题、`②` 同步最新台账的 **「刷新」** 按钮、`③` 下载 `eprjphys_qor_trends.csv` 的 **「导出 CSV」** 按钮。

## 32.3.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展界面（刷新台账）** | `左侧导航栏 → 趋势 → 顶部工具条「刷新」` | 快捷键 `Alt+5`，重新读取本地工程 `.eprjphys/` 质量台账 |
| **扩展界面（导出 CSV）** | `趋势 → 顶部工具条「导出 CSV」` | 浏览器下载 `eprjphys_qor_trends.csv`（无台账记录时处于禁用态） |
| **CLI 命令** | `eprjphys vcs ledger --repo-root . --json` | 在终端输出完整追加式质量台账 JSON 数组 |

## 32.3.3 操作步骤 {#操作步骤}

### 32.3.3.1 刷新台账并确认版本合并模式 {#刷新台账并确认版本合并模式}

1. 按 `Alt+5` 进入 **「趋势」** 工作空间，查看左上角主标题旁的已记录版本计数。
2. 刚在命令行或另一面板完成新的硬件预检运行时，点击顶部工具条右侧的 **「刷新」** 按钮更新当前会话的台账数据。
3. 在筛选栏右侧确认导出粒度：
   - 保持勾选 **「按版本合并」**（默认）：每个硬件提交版本仅输出最新一条签核记录，适合编制里程碑版本演进表；
   - 取消勾选 **「按版本合并」**：保留同一提交下的历次运行记录，适合对比不同签核目标或不同求解工况下的实验批次。

<!-- docs-media:begin id="analytics_qor_trends_and_compare:filter_controls" -->
![质量趋势顶部筛选栏特写：五类指标分类标签、按版本合并开关与工具条](../assets/analytics/trends-and-filters-step-controls.png)
<!-- docs-media:end -->

### 32.3.3.2 导出质量台账 {#下载-csv-文件或通过-cli-提取-json-台账}

1. 点击顶部工具条右上角的 **「导出 CSV」** 按钮。
2. 浏览器自动保存 `eprjphys_qor_trends.csv`，工作空间顶部同步提示导出的版本记录总条数（如 `已导出 QoR 历史趋势 CSV（共 N 条版本记录）`）。
3. 在自动化统计脚本或 CI 后处理环节，也可直接通过 CLI 读取原始台账：

```powershell
# 输出当前工程硬件版本库的完整 QoR 质量台账 JSON
eprjphys vcs ledger --repo-root . --json
```

## 32.3.4 参数说明 {#参数与界面说明}

### 32.3.4.1 导出 CSV 文件字段结构说明 {#导出-csv-文件字段结构说明}

`eprjphys_qor_trends.csv` 首行为 UTF-8 编码表头，采用 `8 列固定元数据 + 动态指标列` 的宽表结构：

`revision, tag, branch, target, status, scope, conditions_hash, timestamp_utc, <metric_1>, <metric_2>, ...`

| 列名 | 字段类别 | 内容说明 |
| --- | --- | --- |
| **`revision`** | 固定元数据 | 硬件版本库提交哈希标识 |
| **`tag`** | 固定元数据 | 该提交关联的受保护发布版本标签名（无标签时为空） |
| **`branch`** | 固定元数据 | 执行签核时记录的所属硬件设计分支名称 |
| **`target`** | 固定元数据 | 本次运行对应的签核目标档位（如 `tapeout-signoff`、`physics-full`、`pr-fast`） |
| **`status`** | 固定元数据 | 签核总体结论代码（`full`、`conditional`、`waived`、`warn`、`fail`、`error`） |
| **`scope`** | 固定元数据 | 计算范围标识（整板或特定子范围） |
| **`conditions_hash`** | 固定元数据 | 求解工况参数摘要指纹，用于在外部数据分析脚本中校验两行数据是否具备同工况可比性 |
| **`timestamp_utc`** | 固定元数据 | 该条签核台账写入时的标准 ISO-8601 UTC 时间戳 |
| **`<metric_1..N>`** | 动态指标列 | 台账中采集的各项电热物理、签核违例与板级规模数值列（某批次未采集的单元格留空） |

## 32.3.5 结果解读 {#结果解读与导出联动}

- **隐式盲水印兼容设计**：在面板设置中开启 **隐式水印** 时，导出的 `eprjphys_qor_trends.csv` 自动嵌入 `EPWM v1` 盲水印且保持各数值列可被 Excel、Pandas 与 R 语言正常按浮点数或整数解析；公开分享 CSV 数据文件前，可在 [导出隐式水印配置](../rules/telemetry-and-watermark.md) 中查看或调整水印开关。
- **结果分析与配置建议**：
  - **在外部脚本中按 `conditions_hash` 分组统计**：使用 Python Pandas 或 Excel 透视表绘制多版本压降与温升折线时，建议先按 `scope` 与 `conditions_hash` 分组过滤，确保同一条回归曲线上的样本点共享相同的电流与环境温度基准。
  - **多方案叠层与铜厚收益对比归档**：在评估 2 层板与 4 层板、或 `1 oz` 与 `2 oz` 铜厚方案的成本与电热性能权衡时，可将各分支签核记录一并导出至 `eprjphys_qor_trends.csv`，直观生成项目评审汇报附表。

## 32.3.6 常见问题 {#注意事项与常见问题}

> [!TIP]
> 在 Excel 中打开 `eprjphys_qor_trends.csv` 时，若包含中文分支说明或自定义标签，推荐使用「数据 → 从文本/CSV」并以 `65001: Unicode (UTF-8)` 编码加载。

<details>
<summary><strong>Q：顶部工具条的「导出 CSV」按钮为何呈灰色禁用状态？</strong></summary>

当前工程的 `.eprjphys/` 台账尚无任何历史签核记录（记录数为 `0`）时，「导出 CSV」处于禁用态。请先前往 **「签核」** 工作空间完成至少一次签核运行，返回 **「趋势」** 点击 **「刷新」** 后即可导出。
</details>

<details>
<summary><strong>Q：导出的 CSV 行数为何少于我在该工程上运行预检的总次数？</strong></summary>

顶部筛选栏默认勾选 **「按版本合并」**，同一提交哈希下的多次重复签核会合并为最新的一行。如需导出每一次签核运行的全部历史行，请先取消勾选 **「按版本合并」**，再点击 **「导出 CSV」**。
</details>

---

## 32.3.7 相关教程 {#相关教程}

- [32.1 多版本趋势](trends-and-filters.md)
- [32.2 指标回归对比](ab-compare-and-export.md)
- [30.4 导出预检报告](../signoff/reports-and-ci-templates.md)
- [12.2 导出水印](../rules/telemetry-and-watermark.md)
