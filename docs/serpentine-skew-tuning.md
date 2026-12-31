# 蛇形等长线延迟加速与回损分析（`serpentine_skew_tuning.py`）

## 物理模型

复用 `mtl_coupled_bus` 对 `n_legs` 根平行耦合走线构造 $2N\times 2N$ 散射参数矩阵，并在内部 U 型拐角处执行精确多端口 Kirchhoff 散射折叠：

$$\mathbf{S}_{\text{2port}} = \mathbf{S}_{ee} + \mathbf{S}_{ei}\mathbf{P}(\mathbf{I}-\mathbf{S}_{ii}\mathbf{P})^{-1}\mathbf{S}_{ie}$$

由展开相位提取群延迟 $\tau_g(f) = -d\angle S_{21}/d\omega$，并与理想几何延迟 $\tau_{\text{geom}} = n_{\text{legs}} L \sqrt{\varepsilon_{\text{eff}}}/c_0$ 对比，量化紧耦合绕线引起的**延迟加速量（ps）**、**延迟效率（%）**及无源性/互易性审计。

## 适用边界

- 忽略 U 型转角辐射与局部拐角电容，严格标记 `confidence_level="screen_only"`。
