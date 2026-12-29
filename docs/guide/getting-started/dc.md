# 4.2 直流压降验证

> 通过闭式欧姆解析解、圆柱过孔孔壁解析公式、开源有限元求解器 `scikit-fem`（P1 三角形网格）以及开源工程板的网格加密收敛测试，验证 EprjPhys 2.5D 直流压降求解器的数值精度与电流守恒性。

## 4.2.1 直线铜条解析对照 {#_4-2-1-核对直流压降对标数据}

在标准 `1 oz`（`35 µm`）均匀直铜条上，取长 `50 mm`、宽 `2 mm`、电流 `3.0 A`、基准铜温 `25 °C`（铜电阻率 $\rho(25\,^\circ\text{C}) = 1.76818 \times 10^{-8}\ \Omega\cdot\text{m}$）。闭式欧姆解析解为：

$$R_{\text{exact}} = \frac{\rho(25\,^\circ\text{C}) L}{W t} = 12.6299\ \text{m}\Omega,\qquad \Delta V_{\text{exact}} = I \cdot R_{\text{exact}} = 37.8896\ \text{mV}$$

| 求解方式 | 网格分辨率 | 压降 $\Delta V$ | 相对解析解偏差 | 单次耗时 |
| --- | --- | ---: | ---: | ---: |
| 闭式解析解 | — | 37.8896 mV | 0.0000% | — |
| EprjPhys 2.5D FVM | `dx = 1.00 mm`（`51 × 2`） | 37.8896 mV | 0.0000% | 10.4 ms |
| EprjPhys 2.5D FVM | `dx = 0.50 mm`（`101 × 4`） | 37.8896 mV | 0.0000% | 36.7 ms |
| EprjPhys 2.5D FVM | `dx = 0.25 mm`（`201 × 8`） | 37.8896 mV | 0.0000% | 151.7 ms |
| `scikit-fem` 12.0.2 P1 FEM | `h = 0.50 mm` | 37.8896 mV | 0.0000% | — |

![在物理预检高级求解参数中配置网格精度与耦合精算模式](../assets/getting-started/accuracy-step-controls.png)

## 4.2.2 圆柱镀铜过孔解析对照

按圆柱环截面解析公式 $R_{\text{via}} = \rho(T) L / [\pi (r_o^2 - r_i^2)]$ 核验四种常见 PCB 过孔规格（`1.6 mm` 板厚，已内置于 `eprjphys kit benchmark`）：

| 过孔规格 | 孔径 / 镀铜厚 / 温度 | EprjPhys 读数 | 闭式解析解 | 相对偏差 |
| --- | --- | ---: | ---: | ---: |
| 标准信号孔 | `0.30 mm` / `20 µm` / `25 °C` | 1.5988 mΩ | 1.5988 mΩ | 0.0000% |
| 高密小孔 | `0.20 mm` / `20 µm` / `25 °C` | 2.4870 mΩ | 2.4870 mΩ | 0.0000% |
| 大电流孔 | `0.40 mm` / `25 µm` / `25 °C` | 0.9550 mΩ | 0.9550 mΩ | 0.0000% |
| 高温工况孔 | `0.30 mm` / `20 µm` / `85 °C` | 1.9685 mΩ | 1.9685 mΩ | 0.0000% |

## 4.2.3 L 形铜母排：`scikit-fem` 开源有限元对照

为检验非均匀二维电流拥挤（90° 内折角奇异点）下的离散误差，构造 `20 mm × 20 mm` 包围盒内挖去左上 `10 mm × 10 mm` 缺口的 L 形 `1 oz` 铜母排（臂宽 `10 mm`，铜温 `25 °C`），左侧 `x = 0` 注入 `5.0 A`，顶部 `y = 20 mm` 流出。对照独立开源有限元求解器 **`scikit-fem` 12.0.2**（P1 三角形网格，`h = 0.25 mm`，`5,038` 节点）：

| 求解器与网格 | 等效电阻 $R_{\text{eff}}$ | 5 A 压降 $\Delta V$ | 相对 `scikit-fem` 偏差 |
| --- | ---: | ---: | ---: |
| `scikit-fem` 12.0.2 P1 FEM（`h = 0.25 mm`） | 1.2913 mΩ | 6.4566 mV | 基准 |
| EprjPhys 2.5D FVM（`dx = 0.50 mm`） | 1.2706 mΩ | 6.3529 mV | −1.61% |
| EprjPhys 2.5D FVM（`dx = 0.25 mm`） | 1.2813 mΩ | 6.4064 mV | −0.78% |
| EprjPhys 2.5D FVM（`dx = 0.125 mm`） | 1.2868 mΩ | 6.4342 mV | −0.35% |

网格步长每减半一次，相对 `scikit-fem` 基准的偏差同步减半（`−1.61% → −0.78% → −0.35%`），呈现清晰的一阶角点收敛行为。`dx = 0.25 mm` 工况已内置于 `eprjphys kit benchmark`。

## 4.2.4 开源工程板网格收敛验证

### 4.2.4.1 DAPLINK 四层板 `+3V3` 供电链路

在 **立创·DAPLINK仿真下载器** 的 `+3V3` 供电链路（`U4.2 → U1.1`，16 颗换层过孔，负载 `0.5 A`，基准铜温 `25 °C`）上比较粗网格与精细网格的收敛表现：

| 指标 | 粗网格 `0.50 mm` | 精细网格 `0.15 mm` | 加密变化幅度 |
| --- | ---: | ---: | ---: |
| `+3V3` 等效电阻 $R_{\text{eff}}$ | 11.551 mΩ | 10.437 mΩ | −9.64% |
| `+3V3` 压降 $\Delta V$ | 5.775 mV | 5.219 mV | −9.63% |
| `+3V3` 最低电位 $V_{\min}$ | 3.29404 V | 3.29460 V | +0.56 mV |
| `+3V3` 铜皮焦耳损耗 $P_{\text{loss}}$ | 2.888 mW | 2.609 mW | −9.66% |

### 4.2.4.2 内置示例板（`eprjphys_demo.epro2`）本机复现

使用随包分发的开源参考板 **立创·地阔星 STM32F103C8T6 开发板**（`src/eprjphys/demo/eprjphys_demo.epro2` 与配套 `power-intent.yaml`），在本地执行三档网格加密测试（`EprjPhys 0.4.3`）：

| 网格步长 `dx` | 有效铜网格数 | 等效电阻 $R_{\text{eff}}$ | 最大压降 $\Delta V_{\max}$ | 焦耳损耗 | 最大 KCL 残差 | 电流守恒 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `0.50 mm` | 400 | 5.849 mΩ | 9.316 mV | 5.8 mW | `2.1e-5 µA` | PASS |
| `0.25 mm` | 1,224 | 5.482 mΩ | 8.760 mV | 5.5 mW | `9.5e-5 µA` | PASS |
| `0.15 mm` | 2,888 | 5.259 mΩ | 8.497 mV | 5.3 mW | `3.0e-5 µA` | PASS |

## 4.2.5 本机复现命令

```powershell
# 1. 运行内置直流直线、过孔与 scikit-fem L 形母排标定
eprjphys kit benchmark --pretty

# 2. 在内置示例板上复现三档网格收敛与 KCL 守恒校验
eprjphys power solve src/eprjphys/demo/eprjphys_demo.epro2 --intent src/eprjphys/demo/power-intent.yaml --dx-mm 0.50 --pretty
eprjphys power solve src/eprjphys/demo/eprjphys_demo.epro2 --intent src/eprjphys/demo/power-intent.yaml --dx-mm 0.25 --pretty
eprjphys power solve src/eprjphys/demo/eprjphys_demo.epro2 --intent src/eprjphys/demo/power-intent.yaml --dx-mm 0.15 --pretty
```

相关教程 · [4.1 验证测试概览](accuracy-and-benchmarks.md) · [4.3 电热耦合验证](thermal.md) · [4.6 精度自测与三块 Demo 板实测对比](demo-accuracy.md)
