# 二维 PCB 热 RC 系统的 Arnoldi/Krylov 模型降阶（MOR）（`krylov_thermal_rom.py`）

## 物理模型
- 对异质铜/FR-4 二维有限体积热系统（400 自由度）以移位反演 `splu(K)` 与二次改进 Gram-Schmidt Arnoldi 构造低阶投影基 `V`，将稳态与瞬态求解压缩 40 倍以上。
- 严格校验正交误差（`< 1e-12`）、直流稳态匹配（`< 1e-10`）与三十年量级瞬态峰值相对误差（`< 1%`）。
- **置信等级**：`verified`。
