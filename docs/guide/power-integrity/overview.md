# 电源完整性（PI）分析指南

> 覆盖仿真准备度审计、无源模型导入、PDN 频域阻抗与负载阶跃、按 IC 目标阻抗、双边电压容差与开关电源串扰。

## 功能简介

在直流压降（IR-Drop）之外，高速与数字电路还需要关注交流电源完整性（AC PI）。EprjPhys 提供完整的板级 PI 工具链：

- **电源树与模型导入（`intent hydrate`）**：导入电源树级联与 MLCC/磁珠寄生参数（ESR/ESL/DC 偏压）；
- **PDN 频域阻抗与负载阶跃（`power zprofile`）**：扫频查看差分 PDN 阻抗曲线与瞬态负载阶跃下的压降过冲；
- **按 IC 负载目标阻抗（`power pdntarget`）**：将每颗 IC 负载端的去耦网络阻抗与目标阻抗掩模逐频段对比；
- **双边电压容差预算（`power margins`）**：叠加静态压降、纹波与动态阶跃，校核双边电压裕量；
- **开关电源噪声串扰（`power crosstalk`）**：评估开关电源纹波及近场耦合在敏感信号接收端的噪声幅值。

![电源与信号完整性面板入口](../assets/signal-integrity/si-impedance-and-studies.png)

> 图中 `①` 为顶部参数栏的 **「阻抗与阶跃」** / **「开关串扰」** 快捷入口；`③` 区域的「信道与制板检查」内同时提供 **「准备度」** 与 **「去耦与目标阻抗」** 一键入口。

## 功能入口

| 分析项 | 扩展 UI 入口 | CLI 命令 | MCP 工具 |
| --- | --- | --- | --- |
| **仿真准备度审计** | `物理 → 阻抗与差分 → 信道与制板检查 → 准备度` | `eprjphys board readiness <板文件>` | `eprjphys_board_readiness` |
| **电源树与模型导入** | `完整性弹窗 → 导入` | `eprjphys intent hydrate <板文件>` | `eprjphys_intent_hydrate` |
| **PDN 阻抗与负载阶跃** | `物理 → 顶部参数栏 → 阻抗与阶跃` | `eprjphys power zprofile <板文件>` | `eprjphys_power_zprofile` |
| **按 IC 目标阻抗检查** | `物理 → 阻抗与差分 → 去耦与目标阻抗` | `eprjphys power pdntarget <板文件>` | `eprjphys_power_pdntarget` |
| **双边电压容差预算** | `完整性弹窗 → 电压容差` | `eprjphys power margins <板文件>` | `eprjphys_power_margins` |
| **开关电源对信号串扰** | `物理 → 顶部参数栏 → 开关串扰` | `eprjphys power crosstalk <板文件>` | `eprjphys_power_crosstalk` |

## 操作步骤

### 第一步：检查仿真准备度与导入无源模型

1. 在物理工作区同步 PCB 后，先点击 **「准备度」** 检查是否缺少叠层损耗角正切、最大电流或接口目标阻抗等输入。
2. 点击顶部参数栏 **「阻抗与阶跃」** 打开完整性工作弹窗，如需导入厂商 MLCC / 电感寄生模型，点击 **「导入」** 加载本地模型文件并保存。

### 第二步：运行 PDN 扫频、阶跃与容差分析

1. 在弹窗中切换 **阻抗与阶跃 / 电压容差 / 开关串扰** 标签，点击运行按钮。
2. 观察频域阻抗曲线是否存在超出目标阻抗掩模的反谐振峰，以及瞬态阶跃响应是否触及电压容差上下限。
3. 点击结果表中的问题器件，弹窗会自动收起并在嘉立创 EDA 中交叉定位到目标 IC 或去耦电容。

## 命令行快速示例

```powershell
# 审计准备度
uv run eprjphys board readiness board.epro2 --pretty

# PDN 频域阻抗与负载阶跃
uv run eprjphys power zprofile board.epro2 --intent power-intent.yaml --pretty

# 按 IC 负载检查去耦与 PDN 目标阻抗
uv run eprjphys power pdntarget board.epro2 --intent power-intent.yaml --pretty

# 双边电压容差与开关串扰
uv run eprjphys power margins board.epro2 --intent power-intent.yaml --pretty
uv run eprjphys power crosstalk board.epro2 --out-html noise.html
```

## 注意事项与常见问题

> [!NOTE]
> 详细的 MLCC 模型格式、电源树配置示例、CI 阈值与物理求解边界，请参阅设计文档 [`docs/design/integrity.md`](../../design/integrity.md) 与 [`docs/si-models.md`](../../si-models.md)。

---

## 相关教程

- [供电与负载配置（power-intent.yaml）](../interface/power-intent.md)
- [信号完整性（SI）分析指南](../signal-integrity/overview.md)
- [铜层 GND 地回流与噪声扫描台](../gnd-return/workbench.md)
