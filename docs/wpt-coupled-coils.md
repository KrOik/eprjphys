# 串-串（SS）无线电能传输耦合线圈（`wpt_coupled_coils.py`）

## 物理模型
- 精确求解 2×2 复数互感 KVL 回路方程（残差 `< 1e-12`），严格核验有功功率守恒（`< 1e-12`），输出最优效率负载、分叉临界耦合系数 `k_crit` 与谐振电容应力。
- **置信等级**：`link_confidence="verified"`，整流与温升评估为 `screen_only`。
