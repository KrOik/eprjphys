# 二维 FVM 铜分流器二线与四线开尔文采样对比

模块：`src/eprjphys/solvers/conductive_2d_fvm_kelvin_4wire_sense.py`

## 说明

对比含引线电阻的二线压降与内部四线 Kelvin 采样电压，核验 KCL 守恒（`< 1e-12`）及 Kelvin 精确隔离分流电阻（`< 1e-12`）（`numerical` / `verified`）。
