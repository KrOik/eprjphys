# 功率 MOSFET 线性区瞬态 SOA 与 Spirito 热失稳分析

模块：[`src/eprjphys/solvers/mosfet_soa_thermal.py`](../src/eprjphys/solvers/mosfet_soa_thermal.py)  
测试：[`tests/test_mosfet_soa_thermal.py`](../tests/test_mosfet_soa_thermal.py)

## 物理模型

- 复用 `thermal_compact_rc.FosterStage` 计算多阶瞬态热阻抗 `Z_th(t) = Σ R_i (1 - e^{-t / τ_i})` 与峰值结温。
- 综合对比封装电流极限、`R_ds(on)` 极限、瞬态热功率极限与线性化 Spirito 电流集中热失稳极限，输出限制机理及多数量级脉宽 SOA 曲线。

## 适用边界与可信等级

- Foster 瞬态热阻抗响应标注 **`thermal_confidence="verified"`**；线性化 Spirito 失稳限值标注 **`screen_only`**。
