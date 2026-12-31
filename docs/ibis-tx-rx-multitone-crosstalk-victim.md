# 多攻击源功率和串扰线性叠加校验

模块：`src/eprjphys/solvers/ibis_tx_rx_multitone_crosstalk_victim.py`

## 说明

核算多路不相关攻击源的最差峰值和与 RMS 功率和串扰，核验叠加恒等式（`< 1e-14`）及范数不等式 `V_rms <= V_wc <= sqrt(M) V_rms`（`analytical` / `verified`）。
