# 签核报告导出与 CI 配置模板生成

> 在硬件签核工作空间（`Alt+3`）通过「导出签核报告」与「更多 ▾」菜单复制 PR 评审汇总 Markdown、下载 SARIF 2.1.0 与 JUnit XML 报告，并一键生成 `eprjphys.yaml` 及 GitHub Actions / Gitea Actions / GitLab CI 流水线模板。

## 功能简介

硬件签核的价值不仅在于单机自查，更在于将「立创·DAPLINK仿真下载器」的签核结论沉淀为 **可审计报告** 与 **自动化 CI/CD 门禁**。**「签核（`Alt+3`）」** 工具条提供完整的产物导出与模板脚手架能力：

- **4 类工业标准签核产物**：一键下载 Markdown / JSON 签核报告、复制 PR 评审汇总 Markdown 到剪贴板、下载 SARIF 2.1.0 代码扫描报告（`.sarif.json`）与 JUnit XML 测试报告（`.junit.xml`）；
- **声明式门禁与 CI 模板生成器**：点击 **「生成 CI 配置模板」** 在页面下方展开交互式模板抽屉，支持预览、复制、下载 `eprjphys.yaml` 项目配置，以及一键下载适配 **GitHub Actions**、**Gitea Actions**、**GitLab CI** 等平台的 YAML 工作流文件。

![硬件签核导出菜单与 CI 流水线配置模板抽屉](../assets/signoff/reports-and-ci-templates.png)

> 图中依次标出：`①` 工具条「重新签核」与「导出签核报告」主按钮、`②` 「更多 ▾」下拉菜单（复制 PR 评审汇总 MD、下载 SARIF 2.1.0、下载 JUnit XML、生成 CI 配置模板）、`③` 下方展开的「CI 流水线配置模板」抽屉（复制/下载 `eprjphys.yaml` 与各平台工作流下载按钮及 YAML 预览区）。

## 功能入口

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展界面（主报告导出）** | `签核（Alt+3）→ 工具条「导出签核报告」` | 签核通过/警告时主按钮自动切换为该项 |
| **扩展界面（专业产物与模板）** | `签核（Alt+3）→ 工具条「更多 ▾」` | 含 PR Markdown、SARIF、JUnit 与 CI 模板生成 |
| **CLI（生成配置与 CI 模板）** | `eprjphys ci init [--board-path <板文件>]` | 在工程根目录生成 `eprjphys.yaml` 与 CI 工作流文件 |
| **CLI（导出与状态查询）** | `eprjphys ci run <板文件> --manifest eprjphys.yaml --out-dir ci-artifacts` · `ci status` · `ci findings` · `ci diff` | 供 CI 流水线归档报告、查询签核状态/违例明细与对比两份签核报告差异 |
| **MCP 工具** | `eprjphys_ci_run` | 返回结构化签核报告 JSON |

## 操作步骤

### 第一步：重新签核或导出主签核报告

1. 在 **「签核（`Alt+3`）」** 完成一次 S0–S5 签核后，若修改了工程或切换了签核目标，可随时点击工具条次按钮 **「重新签核」** 刷新报告。
2. 签核通过（含条件通过、豁免通过、警告通过）时，点击右上角主按钮 **「导出签核报告」**：
   - 若本次签核生成了 PR 汇总文本，浏览器自动下载 `eprjphys-signoff-<板名>-<目标>.md`；
   - 否则自动下载完整结构化 `eprjphys-signoff-<板名>-<目标>.json`。

### 第二步：通过「更多 ▾」菜单导出 PR 汇总、SARIF 与 JUnit

点击顶部工具条右侧 **「更多 ▾」** 展开弹出菜单，在 **「签核产物」** 分组按需操作：

1. **「复制 PR 评审汇总」**（`MD`）：一键将带阶段状态表、关键 KPI 与阻断项摘要的 Markdown 文本复制到系统剪贴板，可直接粘贴到 GitHub / Gitea / GitLab 的 Pull Request 评审评论区。
2. **「下载 SARIF 2.1.0」**（`.sarif`）：下载符合 OASIS SARIF 2.1.0 规范的 `eprjphys-ci.sarif.json`，可直接上传至 GitHub Code Scanning 等代码扫描面板进行行内/规则级追踪。
3. **「下载 JUnit XML」**（`.xml`）：下载标准 `eprjphys-ci.junit.xml`，可直接被 Jenkins、GitLab CI、GitHub Actions 等测试报告插件解析统计通过率与耗时。

![硬件签核「更多 ▾」菜单签核产物分组特写：PR Markdown、SARIF 与 JUnit](../assets/signoff/reports-and-ci-templates-step-controls.png)

> 图中特写标出：`①` 顶部工具条 **「更多 ▾」** 菜单按钮、`②` 「复制 PR 评审汇总 (MD)」、`③` 「下载 SARIF 2.1.0 (.sarif)」、`④` 「下载 JUnit XML (.xml)」。

### 第三步：一键生成并下载 CI 流水线配置模板

1. 在 **「更多 ▾」** 菜单的 **「流水线模板」** 分组点击 **「生成 CI 配置模板」**（格式标签：`配置`）。
2. 页面下方展开 **「CI 流水线配置模板」** 卡片抽屉，包含：
   - **「复制项目配置」**：将声明式硬件签核清单模板（`eprjphys.yaml`）复制到剪贴板；
   - **「下载项目配置」**：下载 `eprjphys.yaml` 配置文件（放置于工程根目录）；
   - **各平台工作流下载按钮**（自动按平台识别并标注，如 **「下载 GitHub Actions (eprjphys-ci.yml)」**、**「下载 Gitea Actions (...)」**、**「下载 GitLab CI (...)」**）：一键下载对应平台的流水线 YAML 文件；
   - **YAML 预览区**：实时预览前 3000 字符的 `eprjphys.yaml` 模板内容；
   - **「收起」**：关闭模板抽屉释放页面空间。

![「更多 ▾」菜单流水线模板生成与重新签核按钮特写](../assets/signoff/reports-and-ci-templates-step-action.png)

> 图中特写标出：`①` 「重新签核」刷新按钮、`②` 「流水线模板 → 生成 CI 配置模板 (YAML)」入口。

## 参数与界面说明

### 1. 「更多 ▾」菜单项与导出文件对照表

| 菜单分组 | 菜单项名称 | 快捷键/格式标签 | 导出文件名 / 行为 | 可用前提 |
| --- | --- | --- | --- | --- |
| **签核产物** | **复制 PR 评审汇总** | `MD` | 复制 Markdown 汇总至剪贴板 | 需先运行一次签核 |
| **签核产物** | **下载 SARIF 2.1.0** | `.sarif` | `eprjphys-ci.sarif.json` | 需先运行一次签核 |
| **签核产物** | **下载 JUnit XML** | `.xml` | `eprjphys-ci.junit.xml` | 需先运行一次签核 |
| **流水线模板** | **生成 CI 配置模板** | `配置` | 展开下方模板抽屉 | 随时可用 |

### 2. 「CI 流水线配置模板」抽屉控件说明

| 控件 | 作用 |
| --- | --- |
| **复制项目配置** | 复制完整 `eprjphys.yaml` 声明式签核配置内容 |
| **下载项目配置** | 保存为本地 `eprjphys.yaml`（`text/yaml` UTF-8） |
| **下载 `<平台>` (`<workflow>.yml`)** | 按后端返回的工作流列表动态识别平台（GitHub Actions / Gitea Actions / GitLab CI 等），一键下载对应 YAML |
| **收起** | 折叠模板抽屉（保留已生成内容，再次打开可快速查看） |

## 结果解读与导出联动

- **典型 CI 流水线集成命令**：

```powershell
# 1. 在仓库根目录初始化 eprjphys.yaml 与 CI 工作流文件
eprjphys ci init --board-path daplink.epro2

# 2. 在 CI Runner 中执行投板终审并同时产出 Markdown / SARIF / JUnit
eprjphys ci run daplink.epro2 --manifest eprjphys.yaml --target tapeout-signoff `
  --out-dir ci-artifacts --pr-comment signoff.md --sarif eprjphys-ci.sarif.json --junit eprjphys-ci.junit.xml
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
# 3. 对比两次签核报告的新增/消除违例与指标变化
eprjphys ci diff baseline-report.json current-report.json --pretty
```

- **关联硬件版本库**。需要把检查结果记录到指定硬件提交时，给 `ci run` 添加 `--repo-root . --commit-id <硬件提交ID>`。用 `eprjphys vcs log --repo-root . --limit 10` 查找提交。使用 `--base-ref` 对比基线时也要指定 `--repo-root`。
- 在 CI 中保留原命令的退出码。即使检查失败，也先归档报告，再让任务以该退出码结束。运行 `eprjphys kit info --skill-dir`，打开输出目录中的 `tool-contract.md`，即可查阅当前安装版本的参数与退出码约定。
- **工程解读与设计指导**：
  - **按评审受众选择报告格式**：向团队评审群或 PR 评论同步结论时优先使用 **「复制 PR 评审汇总」**（人类一眼看清阶段状态、关键 KPI 与阻断摘要）；接入代码安全/静态扫描面板追踪历史违例时上传 **SARIF 2.1.0**；接入构建看板统计通过率与阶段耗时则归档 **JUnit XML**。
  - **分阶段收紧 `eprjphys.yaml` 判定线**：EVT 首轮试产可先以 `pr-fast` 与核心电热/禁布区规则为主，避免过多非关键项阻塞进度；进入 DVT/PVT 量产定型前，切至 `tapeout-signoff` 并将板边净空、阻焊桥、3D 干涉与压降/温升上限全部纳入必选门禁，配合 `eprjphys ci diff` 确保每次小改版都不引入新违例。

![右侧对象检查器本次签核概要、全板物理摘要与技术详情特写](../assets/signoff/reports-and-ci-templates-step-result.png)

> 图中特写展示：`①` 本次签核概要（目标 `投板终审`、已执行 `6 / 6`、阻断策略 `severity>=error`、总耗时 `27.77 s`）、`②` 全板物理摘要（最大压降 `18.647 mV`）、`③` 可展开的「技术详情」折叠区。

## 注意事项与常见问题

> [!TIP]
> 即使尚未运行本地签核，也可以随时点击 **「更多 ▾ → 生成 CI 配置模板」** 先把 `eprjphys.yaml` 与 CI 工作流文件放到仓库中，再按项目实际电源轨与工艺能力微调门禁阈值。

> [!WARNING]
> 若需将导出的 Markdown / JSON / SARIF / JUnit 报告或界面截图公开发布至外部仓库或教程站点，请先在 **「设置」** 中确认 **隐式水印处于关闭状态**，避免对外暴露内部溯源元数据。

<details>
<summary><strong>Q：为什么「复制 PR 评审汇总」「下载 SARIF 2.1.0」「下载 JUnit XML」呈灰色禁用状态？</strong></summary>

这三项产物依赖一次已完成的签核报告结果。请先点击工具条的 **「运行签核」** 或 **「重新签核」**，运行完成后它们会自动恢复可点击状态。
</details>

<details>
<summary><strong>Q：点击「复制 PR 评审汇总」提示复制失败怎么办？</strong></summary>

部分受限 WebView 或浏览器 iframe 环境可能限制剪贴板写入权限。此时可直接点击主按钮 **「导出签核报告」** 将同款 Markdown 汇总保存为本地 `.md` 文件后打开复制。
</details>

---

## 相关教程

- [多阶段硬件签核流水线（S0–S5）与阻断定位](pipeline-and-stages.md)
- [发布标签与二进制独占锁管理](../versions/tags-and-binary-locks.md)
- [CLI、MCP 协议、DAG 宏编排与排障 FAQ](../automation/cli-mcp-and-faq.md)
