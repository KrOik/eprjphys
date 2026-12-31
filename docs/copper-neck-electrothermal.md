# 二维非线性电热耦合铜皮颈缩/拐角与脉冲求解器（`copper_neck_electrothermal.py`）

针对任意二维 PCB 铜皮几何（阶梯颈缩 `make_neck_geometry`、直角/45° 切角拐角 `make_l_bend_geometry` 或自定义二值掩膜），在统一有限体积网格上联立求解：

- **电学传导**：$-\nabla\cdot(t\,\sigma(T)\nabla V)=0$，调和平均界面电导。
- **精确焦耳热分配**：每条内部边焦耳耗散 $0.5\,G_e(V_u-V_v)^2$ 等分写入相邻两单元，确保离散电功率 $\sum P_i = I\cdot V$ 达到机器精度（`< 1e-13`）。
- **稳态热平衡（`solve_copper_neck_steady`）**：$-\nabla\cdot(t\,k(T)\nabla T) + h_{\text{tot}}(T-T_{\text{amb}}) = P_i$，支持双面对流、线性化辐射及等温端钳位（直接对照 Kohlrausch 定理 $\Delta T_{\max}=V^2/(8\rho k)$）。
- **瞬态脉冲（`solve_copper_neck_pulse`）**：集总铜热容与 `backward_euler`/`crank_nicolson`（首步 Rannacher 平滑），逐时步回写温变 $\sigma_{\text{Cu}}(T)$ 并审计累计能量误差。
- **缩颈加宽修复评估（`evaluate_copper_neck_repair`）**：在 `[neck_width_mm, wide_mm]` 区间扫描候选宽度，基线超出 IEC 60028 `250 °C` 温域时仍继续评估加宽方案，返回最小合规宽度 `recommended_neck_width_mm`、温升降幅、电阻降幅与拥挤比改善；可选对比瞬态脉冲温升 `pulse_before` / `pulse_after`。
- **板级缩颈电热分析（`board_copper_neck_study`）**：扫描实板 `board.traces` 的线宽挤压比（`max_w / min_w`，优先电源网），读取 `board.stackup` 铜厚（缺失时显式标记 `thickness_assumed=True`），调用 `evaluate_copper_neck_repair` 给出量化加宽建议。
