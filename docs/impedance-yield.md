# 受控阻抗制造公差蒙特卡洛良率分析（`impedance_yield.py`）

复用仓库内已有闭式传输线模型（Hammerstad-Jensen 微带、LPI 阻焊微带、Wheeler/Wadell 带状线、边耦合差分对），对制造公差下的特性阻抗统计分布、过程能力指数（`Cp` / `Cpk`）、良率与参数灵敏度进行确定性种子蒙特卡洛评估。

## 输入与公差定义

- 支持拓扑：`microstrip`、`coated_microstrip`、`stripline`、`diff_microstrip`、`diff_coated_microstrip`、`diff_stripline`。
- 独立正态分布 $3\sigma$ 公差：线宽 `w_tol_mm`、介质厚度 `h_tol_pct`、铜厚 `t_tol_pct`、相对介电常数 `er_tol_pct`、差分间距 `s_tol_mm`。

## 输出指标

- 分布统计：`z_nominal_ohm`、`z_mean_ohm`、`z_std_ohm`、`z_p5_ohm` / `z_p50_ohm` / `z_p95_ohm`、20 档直方图 `histogram`。
- 良率与能力：`yield_pct`（落在 $[Z_\text{target}(1-\text{tol}), Z_\text{target}(1+\text{tol})]$ 内占比）、`cp`、`cpk`。
- 灵敏度拆解：中心差分归一化弹性 $(\Delta Z/Z)/(\Delta p/p)$（`elasticities`）与标准化 OLS 回归方差贡献 `variance_contributions_pct`（归一化总和 100%，附拟合优度 `r2_fit`）。

## 可信度与限制

- 标注 `model_basis="numerical"`、`confidence_level="screen_only"`：默认假设各工艺公差相互独立，未计入压合流胶导致厚度与 $\varepsilon_r$ 的相关性以及玻纤编织周期性局域起伏。量产签核仍须以板厂叠层 TDR 实测样条为准。
