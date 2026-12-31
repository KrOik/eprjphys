# 板级叠层与 PDN 腔体联合 PDE 审计（`board_stackup_pde_audit.py`）

## 物理模型
- 统一板框、介电常数与叠层几何，联合调用 `multiconductor_fvm_2d`（二维 FVM `[C]/[L]`、`NEXT`、TEM 对偶）与 `pdn_cavity_eigen_2d`（裸板与缝合过孔 `eigsh` 谐振频率漂移），同时核验两套 PDE 引擎的守恒与解析基准。
- **置信等级**：`verified`。
