# SAC305 BGA 焊点 Garofalo 粘塑性蠕变 ODE 与热疲劳寿命初筛

`eprjphys.solvers.solder_joint_viscoplastic_creep_ode` 实现热循环下的 SAC305 BGA 角落焊点双曲正弦 Garofalo-Arrhenius 蠕变本构积分，采用隐式向后欧拉二分法求解刚性高温保载阶段，累积单周非弹性蠕变应变能密度并给出 Darveaux 疲劳寿命初筛估计。

- **控制方程**：$\dot{\gamma}_{cr} = A [\sinh(B \tau)]^n \exp(-Q / RT)$，$\tau = G (\gamma_{tot}(t) - \gamma_{cr}(t))$
- **验证项**：等温零应力恒等式（`T_max == T_min => dW_cr == 0`）、热循环温差单调性
- **可信度**：`screen_only`（0D 角落焊点剪切初筛，签核需三维有限元与实测标定）
