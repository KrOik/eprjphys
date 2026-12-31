# PDN 伴随阻抗灵敏度、去耦优化与热角点分析（`pdn_sensitivity.py`）

本模块围绕已缩减的 $M \times M$ 铜面端口阻抗矩阵 $Z_{\text{cu}}(f)$，提供解析伴随灵敏度、精确秩一去耦优化及温变角点对比能力。

## 1. 精确解析伴随灵敏度（`compute_pdn_port_sensitivities`）

对闭环系统 $Z_{\text{sys}}(f) = \left(Z_{\text{cu}}(f)^{-1} + \operatorname{diag}(Y_{\text{ports}}(f))\right)^{-1}$，端口 0 为负载探针口，端口 $k \ge 1$ 为去耦电容/端接支路：

$$\frac{\partial Z_{00}}{\partial Y_k} = -Z_{0k}^2, \qquad \frac{\partial |Z_{00}|}{\partial p} = \operatorname{Re}\!\left(\frac{Z_{00}^*}{|Z_{00}|}\frac{\partial Z_{00}}{\partial Y_k}\frac{\partial Y_k}{\partial p}\right)$$

结合支路 $Y_k(s) = (\text{ESR}_k + s\,\text{ESL}_k + 1/(s C_k))^{-1}$ 的解析链式法则，输出各端口对 $C_k$、$\text{ESR}_k$、$\text{ESL}_k$ 的精确导数以及在所有反谐振峰/超标频点上的归一化弹性排序。

## 2. 秩一 Sherman-Morrison-Woodbury 去耦优化（`optimize_pdn_decaps`）

筛选候选 MLCC 库时使用精确秩一矩阵更新：

$$\Delta Z_{00}(f) = -\frac{\Delta Y_k(f)\,Z_{0k}(f)^2}{1 + \Delta Y_k(f)\,Z_{kk}(f)}$$

数学上与全矩阵重求逆完全等价；优化结束后自动执行一次完整 $M \times M$ 矩阵重算核验，并在 `ConservationAudit` 中要求相对误差 `< 1e-10`。若传入 `load_step` 参数，则同步对比优化前后时域负载阶跃压降（复用 `pdn_transient.step_response`）。

## 3. 温变角点对比（`compare_pdn_thermal_corners`）

在指定温度集合（如 25/85/105 °C）上联立 IEC 60028 铜电阻率温漂（缩放 $\operatorname{Re}(Z_{\text{cu}})$）与 `resolve_capacitor_derating` 封装级 MLCC 温度退化，定量揭示 X5R/Y5V 与 C0G 在高温下的反谐振偏移差异。
