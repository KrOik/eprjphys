# 一维瞬态热 FVM → Foster → Lanczos Cauer → SPICE 闭环

模块：`src/eprjphys/solvers/step_contact_transient_foster_cauer_roundtrip.py`

## 说明

串联向后欧拉热栈、NNLS Foster 拟合、正交化 Lanczos Cauer 综合与 SPICE `.SUBCKT` 导出，核验能量守恒（`< 1e-12`）、直流热阻（`< 1e-9`）及频域等价（`< 1e-8`）（`numerical` / `verified`）。
