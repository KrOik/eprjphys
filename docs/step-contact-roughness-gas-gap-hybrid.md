# CMY 固点收缩与间隙气体/TIM 并联接触热阻

模块：`src/eprjphys/solvers/step_contact_roughness_gas_gap_hybrid.py`

## 说明

并行耦合粗糙表面固点接触（CMY）与界面间隙导热，核验并联热阻恒等式（`< 1e-14`）及压力/间隙导热率单调降阻（`empirical` / `screen_only`）。
