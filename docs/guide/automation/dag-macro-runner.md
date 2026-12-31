# 33.3 编排宏计划 {#声明式宏计划编排}

> 使用 `eprjphys plan run` 与 `eprjphys plan resume` 编译并按有向无环图拓扑分波执行多步硬件验证与规划流程，通过 JSONL 预写日志保障可审计追踪与安全中断续跑。

## 33.3.1 功能概述 {#功能简介}

在日常投板复核或批量板卡回归场景中，工程师往往需要连续执行“板文件结构校验 → 全板电源轨扫描 → 传输线阻抗与地回流核查 → 缝合过孔规划 → 多阶段硬件预检”等一连串有依赖关系的分析步骤。**声明式宏计划编排**（`eprjphys plan`）将多步任务固化为结构化 JSON 或 YAML 计划文件：

- **DAG 拓扑编译与分波并发**：自动解析各任务节点之间的前后置输入依赖关系，编译为有向无环图（DAG）并按拓扑波次有序调度无冲突的只读计算步骤；
- **JSONL 预写执行日志**：执行全程将每个节点的启动参数、快照指纹、完成状态与耗时实时追加写入预写日志（Write-Ahead JSONL Log）；
- **安全检查点中断续跑**：任务因机器休眠、手动中止或单步配置待修正而中断后，支持通过 `plan resume` 跳过已完成波次，且对状态未决的非幂等写板步骤启用检查点保护，不自动重放写板操作。

<!-- docs-media:begin id="automation_engine_mcp_and_status:step_result" -->
![扩展面板底部状态栏：引擎状态徽章、缓存统计、界面缩放与设置入口](../assets/automation/cli-mcp-and-faq-step-result.png)
<!-- docs-media:end -->

> 图中底部状态栏实时显示本地引擎就绪徽章、工程与结果缓存计数以及后台计算任务执行状态。

## 33.3.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **CLI（启动宏计划）** | `eprjphys plan run <plan.yaml> --log <run.jsonl>` | 校验计划拓扑、按波次执行步骤并写入 JSONL 预写日志 |
| **CLI（从日志断点续跑）** | `eprjphys plan resume <run.jsonl>` | 读取既有预写日志，从上次未完成波次继续执行后续步骤 |
| **CLI（参数与语法查询）** | `eprjphys plan run --help` · `eprjphys plan resume --help` | 查看并发度、超时控制与变量覆盖参数 |
| **耗时汇总分析** | `eprjphys kit timing <run.jsonl>` | 汇总并对比 JSONL 执行日志中各分析步骤的耗时分布 |

## 33.3.3 操作步骤 {#操作步骤}

### 33.3.3.1 编排并启动多步 DAG 宏计划 {#编排并启动多步-dag-宏计划}

1. 在工程目录下准备声明式计划文件（如 `plan.yaml` 或 `plan.json`），按工程复核逻辑声明各分析节点及其前置依赖（例如先运行 `board validate`，通过后并行分波运行 `power scan`、`signal impedance` 与 `signal ground-noise`，最后汇总执行 `ci run`）。
2. 在终端运行 `plan run` 并指定预写日志输出路径：

```powershell
# 编译 plan.yaml 中的步骤依赖图，按拓扑波次执行并全程记录预写 JSONL 日志
eprjphys plan run plan.yaml --log run.jsonl
```

3. 运行期间，编排器首先对整份计划执行静态校验（检测循环依赖、未知动作名或缺失参数），随后按拓扑波次依次推进并在每步状态变更前后刷新 `run.jsonl`。

### 33.3.3.2 从 JSONL 预写日志安全断点续跑 {#从-jsonl-预写日志安全断点续跑}

当长耗时多步计划中途被用户按 `Ctrl+C` 停止或某一步因外部文件占用未完成时：

1. 排查并解决阻塞因素（如关闭外部文件占用或补齐缺失的 `power-intent.yaml`）。
2. 直接传入上一次生成的 `run.jsonl` 日志文件执行续跑命令：

```powershell
# 从预写日志恢复上下文，跳过已成功固化的步骤，继续执行剩余未完成节点
eprjphys plan resume run.jsonl
```

3. 编排器校验日志中已成功步骤的输入板卡快照指纹未发生篡改后，直接复用已完成节点状态并从中断处恢复执行；若检测到日志中存在已发出但结束状态未知的写板节点，编排器会停机提示人工核实板卡状态，不自动重放写板调用。

### 33.3.3.3 统计各波次步骤耗时 {#统计各波次步骤耗时}

计划运行完成后，可配合 `kit timing` 工具对 `run.jsonl` 做性能剖析：

```powershell
# 汇总并对比宏计划日志中各求解与检查步骤的执行耗时
eprjphys kit timing run.jsonl
```

## 33.3.4 参数说明 {#参数与界面说明}

### 33.3.4.1 宏计划核心子命令与文件角色对照 {#宏计划核心子命令与文件角色对照}

| 命令 / 文件 | 角色分类 | 功能与行为说明 |
| --- | --- | --- |
| **`plan.yaml` / `plan.json`** | 声明式计划清单 | 定义步骤 ID、调用的分析动作、输入板卡参数与前置节点依赖列表 |
| **`eprjphys plan run`** | 拓扑编译与执行器 | 执行 DAG 无环校验、计算拓扑执行波次、调度任务并生成预写日志 |
| **`run.jsonl`** | 预写日志（WAL） | 以每行一条 JSON 事件记录各节点准备、开始、完成、产物引用与错误信息 |
| **`eprjphys plan resume`** | 检查点恢复器 | 基于 `run.jsonl` 已固化记录续跑剩余节点，拦截不确定的非幂等写板重放 |

### 33.3.4.2 典型宏计划拓扑波次结构示例 {#典型宏计划拓扑波次结构示例}

| 执行波次 | 代表任务节点 | 波次执行特征 |
| --- | --- | --- |
| **第 1 波（入口核验）** | `board validate` + `board readiness` | 单板结构、叠层与高速/电源分析参数准备度基线核查 |
| **第 2 波（并行物理分析）** | `power scan` · `signal impedance` · `signal ground-noise` | 共享同一只读板卡快照，多个独立物理域分波并行求解 |
| **第 3 波（优化提案规划）** | `patch propose` · `patch stitch` | 基于前一波压降与回流热点生成只读补孔与加宽提案 |
| **第 4 波（综合签核归档）** | `ci run --target tapeout-signoff` | 汇总输出 SARIF / JUnit / Markdown 签核报告并记录退出码 |

## 33.3.5 结果解读 {#结果解读与导出联动}

- **与版本库及 CI 协同**：可将团队标准化的 `plan.yaml` 随 `eprjphys.yaml` 一同纳入版本库管理，在本地大改版自检与远端 CI Runner 中运行完全一致的多域检查序列；各单步动作对应的底层命令说明参见 [命令行工具参考](cli-reference.md)。
- **结果分析与配置建议**：
  - **将只读核验计划与写板计划分层维护**：推荐日常回归宏计划全部由只读分析与规划节点（`validate`、`scan`、`impedance`、`propose`、`ci run`）组成，使得整份 `plan.yaml` 具备 100% 幂等可重入特性，任意时刻中断均可随时执行 `plan resume`。
  - **归档 `run.jsonl` 支撑耗时与审计复盘**：建议将每次里程碑投板前运行的 `run.jsonl` 随签核报告一同归档，既可核验每一步所针对的板文件 SHA-256 指纹，也可通过 `eprjphys kit timing` 追踪随板卡规模增长的各阶段求解耗时变化。

## 33.3.6 常见问题 {#注意事项与常见问题}

> [!NOTE]
> 在执行 `plan resume` 续跑前，若手动在嘉立创 EDA 中修改并重新保存了目标 PCB 文件，由于源板内容哈希已改变，建议重新执行 `eprjphys plan run` 以确保所有波次结果均基于同一版最新板卡快照。

<details>
<summary><strong>Q：宏计划编写时如果不小心把两个步骤配成了互相依赖（循环依赖），运行时会发生什么？</strong></summary>

`eprjphys plan run` 在正式启动任何求解步骤前会先完成完整的有向无环图（DAG）拓扑排序校验；检测到循环依赖或悬空节点引用时会返回退出码 `2` 并指出冲突节点编号，不会产生半成品执行状态。
</details>

<details>
<summary><strong>Q：为什么中断发生在写板步骤期间时，`plan resume` 没有自动重新执行那一步写板？</strong></summary>

写板操作会改变外部板文件或实时画布状态。为保护设计数据不被重复叠加写入，编排器对未收到明确完成确认的写板节点不执行自动重放，提示先核查当前板文件实际落盘状态后再决定后续操作。
</details>

---

## 33.3.7 相关教程 {#相关教程}

- [33.1 命令行参考](cli-reference.md)
- [33.2 接入 MCP](mcp-integration.md)
- [30.1 签核流水线](../signoff/pipeline-and-stages.md)
- [30.5 生成 CI 模板](../signoff/ci-pipeline-templates.md)
