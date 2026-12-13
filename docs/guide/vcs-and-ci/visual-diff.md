# 设计审查：2D 可视化 PCB Diff 与 ECN 物理归因

> 逐层比对两个修订版本的 BOM、器件位姿、网表与铜皮几何，并关联压降、温升、跨分割与阻抗物理回归。

## 功能简介

**设计审查工作区（`Alt+2`）** 面向改版评审与 ECN 核对，在本地对基线版本 A 与目标版本 B 执行全量只读语义 + 几何 + 物理归因比对：

- **四视图 2D Canvas Diff**：支持 `Overlay`（叠加）、`Swipe`（卷帘对比）、`Blink`（闪烁对比）与 `Side-by-Side`（分屏），可按顶层/底层/内层/过孔/焊盘/板框独立开关显示；
- **四级 ECN 风险分级**：自动将变更按 `critical`（高危）/ `high`（高）/ `medium`（中）/ `low`（低）分类筛选；
- **物理回归归因**：同步对比两版之间的多轨压降、热峰、回流跨分割与阻抗违例变化，点击右侧卡片中的 **「打开物理热图 →」** 可直接跳转到物理工作区复查。

![设计审查 2D 可视化 PCB Diff 与物理归因概览](../assets/vcs-and-ci/visual-diff.png)

> 图中依次标出：`①` 顶部重新对比与离线 HTML 报告导出、`②` 导出 ECN CSV、`③` 2D 几何 Diff 画布、ECN/物理归因/BOM 网表切换页签与右侧物理归因概览。

## 功能入口

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展界面** | `左侧导航栏 → 审查` | 快捷键：`Alt+2` |
| **CLI（跨版本物理对比）** | `eprjphys board contrast <旧板> <新板> [--out-md diff.md] [--fail-on-regression]` | 发生回归时返回退出码 `2` |
| **CLI（硬件仓库 Diff）** | `eprjphys chronicle divergence <refA> <refB> [--with-physics]` | 支持生成单文件 2D HTML Diff |
| **MCP 工具** | `eprjphys_board_contrast` · `eprjphys_chronicle_divergence` | 供 AI Agent 自动生成评审结论 |

## 操作步骤

### 第一步：选择基线 A 与目标版本 B

1. 连接已初始化硬件版本库的工程后，按 **`Alt+2`** 进入 **「审查」** 工作区（也可在 **「版本」** 工作区时间线中指定基线 A 与目标 B）。
2. 在画布左上角下拉框确认 **基线 A** 与 **目标 B** 修订号。

### 第二步：执行对比与多视图检视

1. 点击右上角 **「运行对比」**（或 **「重新对比」**）。
2. 在画布顶部切换 **Overlay / Swipe / Blink** 模式，勾选或取消 **顶层 / 底层 / 内层 / 过孔 / 焊盘 / 板框**，或勾选 **「仅变更」** 聚焦改动区域。
3. 在下方抽屉切换 **「ECN 变更」**、**「物理归因」** 与 **「BOM 与网表」** 页签；点击任意变更行即可在画布高亮定位。

### 第三步：导出评审报告

- 点击顶部 **「导出 ECN」** 下载 CSV 变更表；
- 点击 **「离线 HTML 报告」** 导出 100% 离线零外链的 2D 可视化 Diff 单文件网页。

## 命令行快速示例

```powershell
# 跨版本物理回归对比（CI 门禁模式，回归退出码 2）
uv run eprjphys board contrast revA.epro2 revB.epro2 --out-md diff.md --fail-on-regression

# 硬件版本库两提交间语义 + 2D 可视化 Diff
uv run eprjphys chronicle divergence HEAD~1 HEAD --with-physics --out-html visual_diff.html
```

---

## 相关教程

- [硬件版本控制、二进制锁与质量趋势](versions-and-trends.md)
- [多阶段硬件签核门禁（S0–S5）与 CI 流水线](signoff-gate.md)
