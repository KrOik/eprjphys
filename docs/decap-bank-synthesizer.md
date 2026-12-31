# 去耦电容阵列 PDN 阻抗综合

模块：[`src/eprjphys/solvers/decap_bank_synthesizer.py`](../src/eprjphys/solvers/decap_bank_synthesizer.py)  
测试：[`tests/test_decap_bank_synthesizer.py`](../tests/test_decap_bank_synthesizer.py)

## 物理模型与综合流程

- 在对数频点 `f_min .. f_max` 上精确叠加 VRM 支路（`R_vrm + jωL_vrm`）、板间平面电容 `C_plane` 与并联多档通用去耦电容 RLC 模型（含安装电感 `L_mount`）。
- 逐频点严格核验无源性 `Re(Y_total(f)) >= -1e-12`，并自动检测所有局部反谐振阻抗峰。
- 贪心迭代综合器按最差阻抗峰值与超限积分面积自动配置电容档位与颗数，在上限 `max_total_caps` 内尽量满足目标阻抗 `Z_target`。

## 适用边界与可信等级

- 线性集总网络标注为 **`verified`**（单电容谐振点精确等于 `ESR`）。
- 未自动纳入空间腔体驻波模式、局部过孔扩散电感及陶瓷电容直流偏压降额。
