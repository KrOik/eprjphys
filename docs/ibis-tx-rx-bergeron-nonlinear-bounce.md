# 非线性 Bergeron 反射格点与 ESD 钳位二极管

模块：`src/eprjphys/solvers/ibis_tx_rx_bergeron_nonlinear_bounce.py`

## 说明

求解源端串联电阻无损传输线连接开路接收端及分段线性 ESD 钳位二极管的反射波形，核验匹配零反射（`< 1e-14 V`）、每拍 KCL（`< 1e-13 A`）及钳位抑制过冲（`numerical` / `verified`）。
