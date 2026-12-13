# 信号完整性（SI）分析指南

> 完成单端/差分阻抗与偏斜预检、制板公差带与二维截面场、宽带通道 TDR/眼图、邻线串扰扫描以及 Touchstone/SPICE 导出。

## 功能简介

EprjPhys 的信号完整性模块支持嘉立创与 KiCad 板卡，将快速准静态预检与高阶通道分析整合在同一工作流中：

- **阻抗与差分预检（`signal impedance`）**：检查单端微带/带状线 $Z_0$、阻抗突变、差分对 $Z_{\text{diff}}$、耦合比例与延时偏斜（Skew），同时内置嘉立创叠层阻抗正向计算与线宽反推；
- **制板公差带与 2D 截面场（`signal fabband`）**：对比蚀刻/介质公差带与二维截面电磁场分布（电位、电场、磁场、面电流、能流密度）；
- **高速通道、TDR 与 PRBS7 眼图（`signal waveform`）**：对实际布线通道执行宽带 S 参数、TDR 阶跃与线性眼图分析；
- **边缘与宽边串扰扫描（`signal xtalk`）**：扫描同层邻线与跨层宽边 NEXT/FEXT 耦合热点；
- **Touchstone 与无源 SPICE 导出（`signal netlist`）**：一键打包导出标准 `.sNp` 与 ngspice/Xyce 仿真网表 ZIP。

![信号完整性阻抗与差分及信道检查视图](../assets/signal-integrity/si-impedance-and-studies.png)

> 图中依次标出：`①` 电源完整性快捷入口、`②` 切换至 **「阻抗与差分」** 页签、`③` 展开 **「信道与制板检查」** 使用准备度、公差带与截面场、TDR 与线性眼图、邻线串扰、去耦与目标阻抗及 S 参数/SPICE 打包下载。

## 功能入口

| 分析项 | 扩展 UI 入口 | CLI 命令 | MCP 工具 |
| --- | --- | --- | --- |
| **单端/差分阻抗与偏斜** | `物理（Alt+1）→ 阻抗与差分` | `eprjphys signal impedance <板文件>` | `eprjphys_signal_impedance` |
| **制板公差带与 2D 截面场** | `阻抗与差分 → 信道与制板检查 → 公差带与截面场` | `eprjphys signal fabband <板文件>` | `eprjphys_signal_fabband` |
| **高速通道、TDR 与眼图** | `阻抗与差分 → 信道与制板检查 → TDR 与线性眼图` | `eprjphys signal waveform <板文件>`（兼容 `signal channel`） | `eprjphys_signal_waveform` |
| **边缘/宽边近远端串扰** | `阻抗与差分 → 信道与制板检查 → 邻线串扰` | `eprjphys signal xtalk <板文件>` | `eprjphys_signal_xtalk` |
| **Touchstone / SPICE 导出** | `阻抗与差分 → 信道与制板检查 → 下载 S 参数与 SPICE` | `eprjphys signal netlist <板文件>` | `eprjphys_signal_netlist` |

## 操作步骤

### 第一步：查看单端/差分阻抗与偏斜违例

1. 在 **「物理」** 工作区（`Alt+1`）完成一次同步检查后，点击右侧 **「阻抗与差分」** 页签。
2. 查看单端阻抗偏差、差分对阻抗与延时偏斜违例清单；双击任意违例行即可在嘉立创 EDA 中高亮对应走线段。

### 第二步：按网络执行高阶信道与制板检查

1. 展开页签顶部的 **「信道与制板检查」** 面板。
2. 在 **「网络」** 下拉框中选择目标高速信号或差分对（例如 `USB_D+_PA12 / USB_D-_PA11`）。
3. 按需点击 **「公差带与截面场」**、**「TDR 与线性眼图」**、**「邻线串扰」** 查看交互式场图与曲线，或点击 **「下载 S 参数与 SPICE」** 导出 `channels.zip` 供第三方仿真器复核。

## 命令行快速示例

```powershell
# 单端与差分阻抗预检（可指定嘉立创叠层预设）
uv run eprjphys signal impedance board.epro2 --stackup-preset JLC021610 --pretty

# 独立嘉立创阻抗线宽反推（无需板文件）
uv run eprjphys signal impedance --stackup-preset JLC04161H-7628 --solve-width --target-ohm 50 --pretty

# 制板公差带、通道眼图、串扰与网表导出
uv run eprjphys signal fabband board.epro2 --pretty
uv run eprjphys signal waveform board.epro2 --pretty
uv run eprjphys signal xtalk board.epro2 --pretty
uv run eprjphys signal netlist board.epro2 --out-zip channels.zip
```

## 注意事项与常见问题

> [!TIP]
> 详细模型公式、接口规范与验证基准请参阅 [`docs/si-models.md`](../../si-models.md)。

---

## 相关教程

- [电源完整性（PI）分析指南](../power-integrity/overview.md)
- [铜层 GND 地回流与噪声扫描台](../gnd-return/workbench.md)
- [物理修复、虚拟试算与四步缝合](../remedy/stitching-and-patching.md)
