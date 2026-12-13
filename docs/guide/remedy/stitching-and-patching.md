# 物理修复、虚拟试算与四步缝合

> 先在内存中无损预演补孔、走线加宽与四步缝合收益，再通过 DRC 指纹门控安全写入嘉立创 EDA。

## 功能简介

EprjPhys 将物理修复严格拆分为 **「内存无损试算」** 与 **「DRC 门控事务写入」** 两个阶段，确保任何修改都不会静默引入新的 DRC 违例：

1. **过孔分流增量试算（`power viastudy`）**：复用共享直流网格，比较新增过孔前后的压降、损耗与分流占比；
2. **走线加宽虚拟 What-If（`remedy whatif`）**：在内存副本中预演局部走线加宽或补孔对压降与温升的改善；
3. **测地线覆盖审计（`signal coverage`）**：计算全板非地网换层通孔与铜皮到最近参考地孔的测地距离，区分可补孔面积与拓扑不可达面积；
4. **四步扇出与缝合（`remedy stitch`）**：按 **① 焊盘扇出与短线 → ② 电源缝合 → ③ 换层回流 → ④ 地缝合** 的固定顺序规划孔位，并在写入时执行重铺铜、详细 DRC 对比与最多三轮自动剪枝回滚。

![四步缝合与扇出规划界面与覆盖热图](../assets/remedy/four-step-stitching.png)

> 图中依次标出：`①` 四步步骤勾选与最大测地间距参数、`②` 「检查覆盖」与「预览四步方案」、`③` 「一键 DRC 剪枝应用」、`④` 切换覆盖测地距离图层（底图叠加未服务区域、候选缝合孔与阻塞叉号）。

## 功能入口

| 功能 | 扩展 UI 入口 | CLI 命令 | MCP 工具 |
| --- | --- | --- | --- |
| **自由空间补孔 / 加宽建议** | `物理（Alt+1）→ 缝合地过孔` | `eprjphys remedy propose <板文件> [--dry-run \| --apply]` | `eprjphys_remedy_propose` |
| **过孔分流增量试算** | `缝合地过孔 → 勾选建议 → 预览过孔分流` | `eprjphys power viastudy <板文件>` | `eprjphys_power_viastudy` |
| **内存虚拟 What-If 预演** | `物理 → 走线加宽 / 补孔先试算` | — | `eprjphys_remedy_whatif` |
| **测地线回流覆盖审计** | `物理 → 四步缝合与扇出 ▾ → 检查覆盖` | `eprjphys signal coverage <板文件>` | `eprjphys_signal_coverage` |
| **四步缝合规划与写入** | `物理 → 四步缝合与扇出 ▾ → 预览四步方案 / 一键 DRC 剪枝应用` | `eprjphys remedy stitch <板文件> [--apply]` | `eprjphys_remedy_stitch` |
| **修复前后复检对比** | `应用完成后自动复检` | `eprjphys board contrast <改前> <改后>` | `eprjphys_remedy_outcome` |

## 操作步骤

### 第一步：审计覆盖与预览四步方案（纯只读）

1. 在 **「物理」** 工作区（`Alt+1`）或 **「地回流」** 工作台（`Alt+6`）点击 **「四步缝合与扇出 ▾」** 展开规划抽屉。
2. 按需勾选 **① 焊盘扇出与短线**、**② 电源缝合**、**③ 换层回流**、**④ 地缝合**，并设置最大测地距离（默认：地 `3 mm`、电源 `10 mm`、回流 `1.5 mm`）；若填写 **最高频率（MHz）**，系统会自动按介质波长 $\lambda / (20\sqrt{2})$ 收紧地缝合半径上限。
3. 点击 **「检查覆盖」** 查看当前未服务过孔数与待覆盖面积；再点击 **「预览四步方案」**，画布会叠加测地距离热图、候选缝合孔、短线与阻塞点（叉号），并在状态条显示预计的回路电感与转移阻抗节省值。

### 第二步：DRC 门控事务写入与撤销

1. 确认预览方案满意后，点击 **「一键 DRC 剪枝应用」**（仅在嘉立创 EDA 专业版实时连接 PCB 时激活）。
2. 写入引擎会自动重铺铜并对比详细 DRC，若部分候选孔触发新增 DRC 或短线读回校验失败（`STUB_READBACK_FAILED`），会自动撤销并剔除冲突孔重试（最多三轮）。
3. 通过验收的整批修改可在嘉立创 EDA 中按一次 **`Ctrl+Z`** 整体撤销；若仍有未消除的新增错误或 DRC 不完整，系统会自动全量回滚本批修改。

## 命令行快速示例

```powershell
# 1. 审计全板测地线回流与铺铜覆盖，输出离线 HTML 与 JSON
uv run eprjphys signal coverage board.epro2 --ground-nets GND --out-html coverage.html --out-json coverage.json

# 2. 内存中规划四步缝合方案并估算物理收益（不写板）
uv run eprjphys remedy stitch board.epro2 --steps pad,power,return,ground --f-max-mhz 5000 --with-physics --out-html stitch.html --pretty

# 3. 通过本机 lceda-pro 对单板 .eprj3 工程执行 DRC 门控写入
uv run eprjphys remedy stitch MyProject/MyProject.eprj3 --steps return,ground --apply
```

## 注意事项与常见问题

> [!WARNING]
> 命令行 `--apply` 写入依赖本机 `lceda-pro` 能打开并激活目标 PCB，推荐使用含单板的 `.eprj3` 工程；打包格式 `.epro2` 建议在编辑器内通过扩展应用；KiCad 仅支持分析与内存虚拟规划。

---

## 相关教程

- [直流压降、过孔载流与电热耦合](../physics/dc-thermal.md)
- [铜层 GND 地回流与噪声扫描台](../gnd-return/workbench.md)
- [设计审查：2D 可视化 PCB Diff 与 ECN 归因](../vcs-and-ci/visual-diff.md)
