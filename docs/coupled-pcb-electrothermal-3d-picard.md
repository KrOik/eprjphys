# 三维稳态非线性电热耦合 Picard FVM

模块：`src/eprjphys/solvers/coupled_pcb_electrothermal_3d_picard.py`

## 控制方程与方法

- 阻尼 Picard 迭代联立三维温变铜导率电流场 `div(sigma(T) grad(V)) = 0` 与三维 FR-4/铜堆叠热传导场 `div(k grad(T)) + sigma(T)|grad(V)|^2 = 0`。

## 验证基准

- 同步核验三维电流守恒 `< 1e-12` 与焦耳产热-对流散热能量守恒 `< 1e-11`。
- 零电压激励下精确保持等温零功耗。
- 可信度标签：`verified`。
