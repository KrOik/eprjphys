# 过孔焊盘向铜平面直流扩散电阻 FVM

模块：`src/eprjphys/solvers/conductive_3d_fvm_aniso_via_pad_spreading.py`

## 说明

二维均匀铜皮直流有限体积求解中心焊盘至外边界接地扩散电阻，核验 KCL 守恒（`< 1e-12`）与 1 oz/2 oz 铜厚反比标度（`< 1e-12`）（`numerical` / `verified`）。
