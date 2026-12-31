# 各向异性 PCB 叠层热等效均匀化（`pcb_thermal_homogenization.py`）

## 物理模型与控制方程

对由铜箔与介质层组成的多层 PCB 局部区域（ROI），计算等效热参数：

- **面内有效导热率（Voigt 上界）**：$k_{xy,\text{eff}} = \frac{1}{H}\sum_i t_i \left[\alpha_i k_{\text{Cu}} + (1 - \alpha_i) k_{\text{diel},xy,i}\right]$
- **逐层二维 Hashin–Shtrikman 界**：对于局部覆铜层（$0 < \alpha_i < 1$），给出各向同性二维两相复合材料的严格上下界 $[k_{\text{HS}-}, k_{\text{HS}+}]$，量化走线拓扑连通性带来的不确定区间。
- **法向串联导热率（无孔）**：$k_{z,\text{bare}} = H \Big/ \sum_i \frac{t_i}{\alpha_i k_{\text{Cu}} + (1 - \alpha_i) k_{\text{diel},z,i}}$
- **通孔阵列法向增强**：$k_{z,\text{eff}} = k_{z,\text{bare}} + \frac{A_{\text{via,Cu}}}{A_{\text{ROI}}} k_{\text{Cu,via}}$，其中 $A_{\text{via,Cu}}$ 为电镀孔壁圆环截面面积之和。
- **等效体积热容与热扩散率**：$(\rho c_p)_{\text{eff}} = \frac{1}{H}\sum_i t_i [\alpha_i (\rho c_p)_{\text{Cu}} + (1-\alpha_i)(\rho c_p)_{\text{diel}}]$，$D_{xy} = k_{xy,\text{eff}}/(\rho c_p)_{\text{eff}}$，$D_z = k_{z,\text{eff}}/(\rho c_p)_{\text{eff}}$。

## 接口

- `homogenize_pcb_thermal_stackup(layers, *, via_count=0, ...)`
- `hashin_shtrikman_2d_bounds(alpha, k_phase1_w_mk, k_phase2_w_mk)`
- `board_homogenize_thermal_stackup(board, *, roi_bounds_mm=None)`：基于 `shapely.ops.unary_union` 对各层铜皮/走线/焊盘去重求交并统计 ROI 内通孔横截面积。

## 验证与适用边界

- 解析界验证：任意 $\alpha \in [0, 1]$ 满足 $k_{\text{series}} \le k_{\text{HS}-} \le k_{\text{HS}+} \le k_{\text{parallel}}$ 且相交换对称。
- 独立三维数值交叉核验：绝热侧壁多层平板在 `thermal_volume.solve_coupon` 中的一维垂直温升与等效 $R_z$ 计算一致（相对误差 $< 10^{-5}$）。
- 已知局限：盲埋孔仅贯穿部分介质层时需分段建模；当板文件存在缺省层厚/材料时，结果严格标记 `confidence_level="screen_only"`。
