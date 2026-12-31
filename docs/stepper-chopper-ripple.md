# 步进电机 PWM 斩波纹波与反电势限速（`stepper_chopper_ripple.py`）

## 物理模型
- 闭式求解慢/快/混合衰减模式下周期稳态 RL 充放电电流轨迹，核验首尾周期闭合误差（`< 1e-12 A`），输出纹波比例、绕组铜损与反电势稳流转速上限。
- **置信等级**：`rl_confidence="verified"`，动态转矩裕度为 `screen_only`。
