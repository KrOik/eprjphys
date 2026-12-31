# 功率电感磁芯损耗、饱和与自热耦合

模块：[`src/eprjphys/solvers/inductor_core_loss.py`](../src/eprjphys/solvers/inductor_core_loss.py)  
测试：[`tests/test_inductor_core_loss.py`](../tests/test_inductor_core_loss.py)

## 物理模型

- **软饱和电感**：采用按材料膝点指数标定的有理衰减曲线，`i_peak == i_sat` 时感量严格下降 30%。
- **Steinmetz / iGSE 磁芯损耗**：提供通用 `ferrite_power`、`metal_powder`、`nanocrystalline` 三类预设，并按占空比修正三角波磁通斜率不对称损耗（`D = 0.5` 时修正系数严格为 `1.0`）。
- **电热自洽耦合**：联立 IEC 60028 铜阻温升系数与集总热阻 `R_th` 进行不动点迭代，严格分离直流铜损 `p_dc_w`、交流纹波铜损 `p_ac_w`（精确三角波有效值 `ΔI / √12`）与磁芯损耗 `p_core_w`，并识别热失控。

## 适用边界与可信等级

- 统一标注为 **`screen_only`**：未包含具体匝数 `N`、有效截面积 `A_e`、PCB 铺铜扩展散热与局部风速变化。
