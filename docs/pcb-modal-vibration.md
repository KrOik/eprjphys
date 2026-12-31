# PCB 弯曲模态振动、Steinberg 疲劳与声学啸叫评估

模块：[`src/eprjphys/solvers/pcb_modal_vibration.py`](../src/eprjphys/solvers/pcb_modal_vibration.py)  
测试：[`tests/test_pcb_modal_vibration.py`](../tests/test_pcb_modal_vibration.py)

## 物理模型与控制方程

- 基于各向异性 Kirchhoff–Love 薄板理论求解四边简支（`ssss` 精确 Navier 双正弦特征值）以及 `cccc`、`scsc`、`cfff`（Warburton Rayleigh–Ritz 闭式估计）前 6 阶固有频率。
- 按 Miles 公式计算随机振动均方根加速度 `G_rms` 与 `3σ` 中心挠度，并对照 Steinberg 2000 万次疲劳经验限值评估 BGA / QFP / MLCC / DIP 安全裕量。
- 扫描 `20 Hz – 20 kHz` 听觉频段内的模态频率与开关/PWM 频率重合风险（±15% 容差）。

## 适用边界与可信等级

- `ssss` 模态频率标注 **`modal_confidence="verified"`**；整板疲劳寿命与声学风险标注 **`screen_only`**。
