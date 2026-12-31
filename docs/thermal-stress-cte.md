# PCB 热机耦合翘曲、过孔 Z-CTE 与焊点疲劳初筛

模块：`src/eprjphys/solvers/thermal_stress_cte.py`

## 物理模型与适用边界

| 接口 | 控制方程 / 经验模型 | `model_basis` | `confidence_level` | 适用条件与局限 |
| --- | --- | --- | --- | --- |
| `solve_stackup_warpage_clpt` | 经典层合板理论（CLPT）6×6 对称 `[A B; B D][ε₀; κ] = [Nᵀ; Mᵀ]` | `analytical` | `verified` | 小挠度（`bow ≤ 0.5h`）、均匀 `ΔT`、线弹性各向同性层；局部铜厚按 Voigt 混合律等效 |
| `estimate_via_barrel_cte_fatigue` | 过 `Tg` 分段 Z 轴热膨胀 + 一维孔壁/介质刚度分载 + Coffin-Manson 寿命估算 | `empirical` | `screen_only` | 早期热循环初筛，未计入焊盘分层、空洞、孔口微裂纹与非均匀电镀厚度 |
| `estimate_solder_joint_fatigue` | Engelmaier（IPC-SM-785）剪切应变范围 `γ = |ΔCTE|·DNP·|ΔT|/h` 与 `N50` | `empirical` | `screen_only` | 无引脚 QFN/BGA 角焊点一阶初筛，未覆盖长时间蠕变、跌落/振动与金属间化合物脆化 |
| `board_thermal_mechanical_screening` | 从实板 `stackup`、`outline`、`vias`、`components/pads` 聚合上述三项 | `empirical` | `screen_only` | 未提供板材实测 `E/CTE/Tg` 时使用标称 FR-4/铜/封装默认值，结果明确标记为 `screen_only` |

## 守恒与解析验证

- **对称叠层**：正负 `z` 对称时 `B = 0`、`Mᵀ = 0`，曲率残差 `< 1e-14`。
- **双金属条解析解**：两层等泊松比各向同性叠层在双轴热载荷下与 Timoshenko 闭式曲率一致（相对误差 `< 1e-12`）。
- **静力平衡审计**：检查 `||ABD·x - rhs|| / ||rhs||`、净合力 `ΣN_k = 0`、净力矩 `ΣM_k = 0`（容差 `< 1e-9`）。
- **IPC-A-600 翘曲限值**：按矩形跨度弦高 `w_sag = |κ|·L²/8` 计算 `bow%`，默认限值 `0.75%`。

## 回归测试

- `tests/test_thermal_stress_cte.py`：覆盖对称零曲率、Timoshenko 双金属解析解、非对称铜覆盖率跨度与 `ΔT` 缩放、跨 `Tg` 突变与 DNP 单调性、实板 `demo_board_path()` 端到端初筛及异常输入校验。
