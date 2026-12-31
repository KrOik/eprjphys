# 时域修正节点分析（MNA）PDN 瞬态跌落求解器（`mna_pdn_transient_spice.py`）

## 物理模型
- 稀疏 `splu` 向后欧拉求解四级 PCB PDN 微分代数方程组（VRM → 大电解电容 → 平面电感 → MLCC 去耦 → 动态脉冲负载），严格核验直流稳态匹配（`< 1e-12 V`）与每步 KCL 残差（`< 1e-11`）。
- **置信等级**：`verified`。
