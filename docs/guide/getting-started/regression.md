# 4.5 多板回归统计

> 汇总 EprjPhys 在多复杂度开源板卡上的网格收敛、物理守恒门禁、内置解析与开源 FEM 回归验收标准，以及接入外部开源求解器（`Elmer FEM`、`OpenEMS`、`Ngspice`）的自动化回归流程。

## 4.5.1 回归验收维度 {#_4-5-1-20-块开源板卡多复杂度回归统计}

EprjPhys 的版本发布与持续回归测试不再依赖未公开或不可本机复现的商业仿真对比表，而是围绕四类人人可独立复验的工程指标建立回归基线：

1. **闭式解析解门禁**：直线铜条欧姆压降、圆柱过孔孔壁电阻、JEDEC 2R 结温网络、双层一维导热与能量守恒。
2. **开源求解器交叉门禁**：使用 `scikit-fem`（BSD-3-Clause）独立求解 L 形铜母排二维电流拥挤、二维热扩散与二维截面特征阻抗。
3. **板厂公开叠层表门禁**：覆盖 `JLC04161H-7628` 与 `JLC04161H-3313` 常用 50 / 90 / 100 Ω 叠层的正向阻抗计算与逆向线宽反算。
4. **多复杂度板卡守恒与收敛门禁**：涵盖 2 层控制板、4–6 层驱动/接口板至 10–12 层高密主控板的基尔霍夫电流守恒（KCL）、网格加密收敛性与渐进/全量求解一致性。

![大型多层板 2.5D 供电网络压降热力分布](../assets/getting-started/largeboard-power-heatmap.png)

## 4.5.2 内置回归门限与基准表现（`EprjPhys 0.4.3`）

以下为 `eprjphys kit benchmark --pretty` 在 `Python 3.12` + `NumPy 2.5.5` + `SciPy 1.18.1` + `scikit-fem 12.0.2` 下的全部内置回归套件汇总：

| 回归套件 | 基准来源 | 指标数 | 允许容差门限 | 本次最大偏差 | 回归判定 |
| --- | --- | ---: | ---: | ---: | --- |
| 直线铜条直流压降（FVM） | 闭式欧姆解析解 | 1 | ≤ 5.0% | 0.0000% | PASS |
| 直线铜条直流压降（P1 FEM） | `scikit-fem` P1 三角形 FEM | 1 | ≤ 5.0% | 0.0000% | PASS |
| 圆柱过孔孔壁直流电阻 | 圆柱环截面闭式解析公式 | 4 | ≤ 0.1% | 0.0000% | PASS |
| L 形铜母排二维电流拥挤 | `scikit-fem` 12.0.2 P1 FEM | 2 | ≤ 2.0% | 0.7778% | PASS |
| JEDEC 2R 结温与热流分流 | 闭式 2R 热阻网络 | 6 | ≤ 0.5% / ≤ 1e-9 W | 0.0000% | PASS |
| 双层穿透导热与不对称对流 | 闭式 1D 多层热阻网络 | 2 | ≤ 0.5% | 0.0555% | PASS |
| 嘉立创受控阻抗叠层标定 | 嘉立创公开 4 层叠层表 | 10 | ≤ 5.0% | 2.6821% | PASS |

## 4.5.3 多板网格加密与单次求解耗时观测

以下列出不同层数与规模的开源工程板在本机求解时的典型耗时与自洽性表现（详见 [4.2 直流压降验证](dc.md)、[4.3 电热耦合验证](thermal.md)、[4.4 传输线阻抗验证](imp.md) 与 [4.9 大板求解性能基准](performance-and-thermal-check.md)）：

| 测试类别 | 代表板卡 / 几何 | 本机求解模型 | 典型单次耗时 | 自洽性 / 收敛验证 |
| --- | --- | --- | ---: | --- |
| 直流压降（内置示例板） | 立创·地阔星（`eprjphys_demo.epro2`） | 2.5D FVM（`0.50 → 0.15 mm`） | 4.13–4.76 s（含 CLI 读板） | `R_eff` 单调收敛，KCL `< 1e-4 µA` |
| 直流压降（DAPLINK 4L） | 立创·DAPLINK（`+3V3`，`0.15 mm`） | 2.5D FVM | 2.21 s | 粗/细网格收敛至 `10.437 mΩ` |
| 多层散热（DAPLINK 4L） | 立创·DAPLINK（`0 / 4 / 9` 散热过孔） | 2.5D 多层热扩散 | 0.136–0.139 s | 顶面降温 `6.50 K`、背面升温 `4.93 K` |
| 二维截面阻抗 | `JLC04161H-7628` 四组截面 | 2D P2-FEM / 2D FVM | 0.22–0.40 s / 0.07–0.14 s | 双后端互差 `0.23%–0.35%` |
| 大板渐进热检（`0.4.2+`） | 2 层双源板至 4 层十六源板 | 2.5D 渐进热检 HTTP | 0.219–5.400 s | 渐进与全量最大温差 `< 0.0004 °C` |

## 4.5.4 接入外部开源求解器回归（`--reference-json`）

若团队使用开源三维有限元（`Elmer FEM`）、开源三维全波电磁仿真（`OpenEMS`）、开源电路仿真（`Ngspice`）或实验室仪器实测数据建立自定义回归集，可按以下结构编写 JSON 基准文件并交由 `eprjphys kit benchmark` 自动门禁验收： <!-- eds-allow: copy -->

```json
{
  "cases": [
    {
      "case_id": "elmer_thermal_slab_01",
      "domain": "thermal_steady",
      "solver_source": "Elmer FEM",
      "description": "4-layer board hotspot peak temperature cross-check",
      "metrics": [
        {
          "name": "peak_temp_c",
          "expected": 72.5,
          "unit": "C",
          "tolerance": { "max_rel_err_pct": 5.0 }
        }
      ],
      "actual_metrics": { "peak_temp_c": 72.88 }
    }
  ]
}
```

执行回归命令（任一项超差时进程返回退出码 `1`，可直接接入本地脚本或 CI）：

```powershell
eprjphys kit benchmark --reference-json my_open_solver_refs.json --pretty
```

相关教程 · [4.1 验证测试概览](accuracy-and-benchmarks.md) · [4.7 全引擎标准算例验证](canonical-benchmark.md) · [4.8 实板全网络多域验证](realboard-benchmark.md)
