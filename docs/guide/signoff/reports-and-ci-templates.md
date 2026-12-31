<span id="硬件签核报告导出"></span> <!-- eds-allow: copy -->
# 30.4 导出预检报告

> 在硬件预检工作空间中通过「导出预检报告」与「更多 ▾」菜单导出 Markdown / JSON 主签核报告、PR 评审汇总、SARIF 2.1.0 与 JUnit XML 报告，并通过 CLI 比对两次签核报告差异。

## 30.4.1 功能概述 {#功能简介}

**硬件预检报告导出** 用于将 **「签核」** 工作空间的 S0–S5 多阶段核验结论与违例明细转化为标准化交付文件，服务于团队设计评审、代码托管平台静态扫描与测试看板统计：

- **主签核报告下载**：一键保存完整的 Markdown 汇总报告或结构化 JSON 签核报告；
- **三类平台集成产物**：通过 **「更多 ▾」** 菜单支持 **「复制 PR 评审汇总」**（Markdown 剪贴板复制）、**「下载 SARIF 2.1.0」**（`.sarif.json` 静态扫描格式）与 **「下载 JUnit XML」**（`.junit.xml` 单元测试报告格式）；
- **跨批次签核报告比对**：配合 CLI `eprjphys ci diff` 命令可对比前后两份签核 JSON 报告，量化新增违例、已消除违例与核心物理指标变化。

<!-- docs-media:begin id="signoff_pipeline_and_reports:more_menu" -->
![硬件预检工具条导出预检报告按钮与更多产物下拉菜单](../assets/signoff/reports-and-ci-templates.png)
<!-- docs-media:end -->

> 图中顶部工具条展示：`①` 「重新预检」与主按钮「导出预检报告」、`②` 「更多 ▾」菜单中的签核产物分组（复制 PR 评审汇总、下载 SARIF 2.1.0、下载 JUnit XML）。

## 30.4.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展界面（主报告导出）** | `左侧导航栏 → 签核 → 工具条「导出预检报告」` | 快捷键 `Alt+3`，签核通过、豁免通过或警告通过时主按钮切换为该项 |
| **扩展界面（多格式产物）** | `签核 → 工具条「更多 ▾」→「签核产物」分组` | 提供 PR Markdown 复制、SARIF 2.1.0 下载与 JUnit XML 下载 |
| **CLI（批量产出报告）** | `eprjphys ci run <板文件> --manifest eprjphys.yaml --out-dir ci-artifacts --pr-comment signoff.md --sarif eprjphys-ci.sarif.json --junit eprjphys-ci.junit.xml` | 一次执行同步写入全套签核报告产物 |
| **CLI（查询与报告对比）** | `eprjphys ci status` · `eprjphys ci findings` · `eprjphys ci diff <旧报告.json> <新报告.json>` | 查询最近签核状态、筛选违例明细或比对两份签核报告差异 |
| **MCP 工具** | `eprjphys_ci_run` | 返回完整结构化签核报告 JSON 数据 |

## 30.4.3 操作步骤 {#操作步骤}

### 30.4.3.1 刷新签核状态并导出主签核报告 {#刷新签核状态并导出主签核报告}

1. 在 **「签核」** 工作空间完成 S0–S5 流水线运行；若期间调整了版图或切换了签核目标档位，点击工具条次按钮 **「重新预检」** 更新当前报告。
2. 当签核结论处于通过态（完全通过、条件通过、豁免通过或警告通过）时，点击右上角主按钮 **「导出预检报告」**：
   - 当前报告包含 PR 评审汇总文本时，浏览器自动下载 `eprjphys-signoff-<板名>-<目标>.md`；
   - 未生成汇总文本时，浏览器下载完整结构化 `eprjphys-signoff-<板名>-<目标>.json`。

### 30.4.3.2 导出评审结果 {#复制-pr-评审汇总与下载-sarif-junit-报告}

点击顶部工具条右侧 **「更多 ▾」** 展开下拉菜单，在 **「签核产物」** 分组按用途选择：

1. **「复制 PR 评审汇总」**（标签 `MD`）：将包含 S0–S5 阶段状态表、全板关键物理 KPI 与阻断项摘要的 Markdown 文本写入系统剪贴板，可直接粘贴至 GitHub、Gitea 或 GitLab 的 Pull Request / Merge Request 评论区。
2. **「下载 SARIF 2.1.0」**（标签 `.sarif`）：下载符合 OASIS SARIF 2.1.0 规范的 `eprjphys-ci.sarif.json` 文件，支持上传至 GitHub Code Scanning 等静态代码分析面板按规则代码追踪违例生命周期。
3. **「下载 JUnit XML」**（标签 `.xml`）：下载标准 `eprjphys-ci.junit.xml` 文件，支持 Jenkins、GitLab CI、GitHub Actions 等构建平台的测试报告解析器统计阶段通过率与执行耗时。

<!-- docs-media:begin id="signoff_pipeline_and_reports:more_controls" -->
![更多菜单中的签核产物导出项特写](../assets/signoff/reports-and-ci-templates-step-controls.png)
<!-- docs-media:end -->

> 图中特写标出：`①` 工具条 **「更多 ▾」** 按钮、`②` 「复制 PR 评审汇总 (MD)」、`③` 「下载 SARIF 2.1.0 (.sarif)」、`④` 「下载 JUnit XML (.xml)」。

### 30.4.3.3 在命令行归档报告与对比两次签核差异 {#在命令行归档报告与对比两次签核差异}

在本地回归脚本或 CI 任务中，可通过 `--out-dir` 一次性归档多格式产物，并用 `ci diff` 对比改板前后的两份签核 JSON 报告：

```powershell
# 1. 运行投板终审并输出完整报告目录、PR 评论 Markdown、SARIF 与 JUnit XML
eprjphys ci run daplink.epro2 --manifest eprjphys.yaml --target tapeout-signoff `
  --out-dir ci-artifacts --pr-comment signoff.md `
  --sarif eprjphys-ci.sarif.json --junit eprjphys-ci.junit.xml

# 2. 对比基线签核报告与当前签核报告的新增/消除违例及物理 KPI 差值
eprjphys ci diff baseline-report.json ci-artifacts/signoff-report.json --pretty
```

## 30.4.4 参数说明 {#参数与界面说明}

### 30.4.4.1 导出菜单项与产物格式对照表 {#导出菜单项与产物格式对照表}

| 入口位置 | 操作名称 | 格式标识 | 输出目标 / 默认文件名 | 可用条件 |
| --- | --- | --- | --- | --- |
| **工具条主按钮** | **导出预检报告** | `.md` / `.json` | `eprjphys-signoff-<板名>-<目标>.md`（或 `.json`） | 已完成签核且无未豁免阻断项 |
| **更多 ▾ → 签核产物** | **复制 PR 评审汇总** | `MD` | 系统剪贴板（Markdown 格式表格与摘要） | 已完成至少一次签核运行 |
| **更多 ▾ → 签核产物** | **下载 SARIF 2.1.0** | `.sarif` | `eprjphys-ci.sarif.json` | 已完成至少一次签核运行 |
| **更多 ▾ → 签核产物** | **下载 JUnit XML** | `.xml` | `eprjphys-ci.junit.xml` | 已完成至少一次签核运行 |

### 30.4.4.2 右侧检查器签核概要字段说明 {#右侧检查器签核概要字段说明}

<!-- docs-media:begin id="signoff_pipeline_and_reports:inspector_summary" -->
![右侧对象检查器本次签核概要、全板物理摘要与技术详情特写](../assets/signoff/reports-and-ci-templates-step-result.png)
<!-- docs-media:end -->

> 图中特写展示：`①` 本次签核概要（签核目标 `投板终审`、已执行 `6 / 6`、阻断策略 `severity>=error`、总耗时 `27.77 s`）、`②` 全板物理摘要（最大压降 `18.647 mV`）、`③` 「技术详情」折叠区。

## 30.4.5 结果解读 {#结果解读与导出联动}

- **与硬件版本库质量台账联动**：通过 CLI 执行 `eprjphys ci run` 时附加 `--repo-root . --commit-id <硬件提交ID>`（可通过 `eprjphys vcs log --repo-root . --limit 10` 查询提交号），可将本次签核的核心物理与违例指标写入 `.eprjphys/` 质量台账，供 **「版本」** 与 **「趋势」** 工作空间读取展示；自动化工作流脚手架配置参见 [持续集成流水线模板生成](ci-pipeline-templates.md)。
- **结果分析与配置建议**：
  - **按协作场景选用报告格式**：日常代码与硬件合并评审适合使用 **PR 评审汇总 Markdown** 在评论区直观展示阶段表格；安全合规与历史违例消减追踪适合归档 **SARIF 2.1.0**；多板卡每日构建看板统计耗时与通过率适合归档 **JUnit XML**。
  - **CI 任务退出码保留建议**：在自动化构建脚本中运行 `eprjphys ci run` 时，建议先上传归档 `ci-artifacts` 目录下的报告文件，再按命令原始退出码（`$LASTEXITCODE`）结束流水线步骤，确保门禁拦截的同时保留完整可查阅报告。

## 30.4.6 常见问题 {#注意事项与常见问题}

> [!WARNING]
> 将导出的 Markdown、JSON、SARIF、JUnit 报告或面板截图发布至公开代码仓库前，建议在 [导出隐式水印配置](../rules/telemetry-and-watermark.md) 中核对隐式水印开关状态，按团队信息公开策略管理内嵌溯源元数据。

<details>
<summary><strong>Q：「更多 ▾」菜单中的「复制 PR 评审汇总」「下载 SARIF 2.1.0」「下载 JUnit XML」为何呈灰色不可点击？</strong></summary>

这三项导出功能基于当前会话已完成的签核结果生成。请先点击工具条的 **「运行预检」** 或 **「重新预检」**，待流水线执行完毕后菜单项自动恢复可用状态。
</details>

<details>
<summary><strong>Q：在部分内嵌浏览器环境中点击「复制 PR 评审汇总」提示剪贴板写入受限时如何获取文本？</strong></summary>

部分受限 WebView 或 iframe 宿主环境限制直接写入系统剪贴板。此时可点击主按钮 **「导出预检报告」** 将同款 Markdown 汇总下载为本地 `.md` 文件后打开复制。
</details>

---

## 30.4.7 相关教程 {#相关教程}

- [30.1 签核流水线](pipeline-and-stages.md)
- [30.5 生成 CI 模板](ci-pipeline-templates.md)
- [31.3 发布版本](../versions/release-tags.md)
- [12.2 导出水印](../rules/telemetry-and-watermark.md)
