# 双层 TIM 与均热板热接触串联叠层

模块：`src/eprjphys/solvers/step_contact_two_layer_tim_stack.py`

## 模型与验证

- **控制方程**：芯片 → TIM1 → 均热板 → TIM2 → 散热器串联热阻栈（含界面空洞率有效面积折减）。
- **验证判据**：串联热阻可加性与各节点热流守恒 `< 1e-13`，空洞率增大严格推高结温。
- **可信等级**：`analytical` / `verified`（一维热栈模型）。
