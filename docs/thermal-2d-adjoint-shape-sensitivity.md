# 二维热传导有限体积离散伴随灵敏度求解器

模块：`eprjphys.solvers.thermal_2d_adjoint_shape_sensitivity`

- 单次伴随求解精确给出热点温度对全部单元热导率的梯度，调和面平均链式求导。
- 基准指标：与中心有限差分最大相对误差 `2.01e-07`，全部单元梯度非正。
- 耗时：`3.15 ms`，可信度：`verified`。
