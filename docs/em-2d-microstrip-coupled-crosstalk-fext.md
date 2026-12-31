# 弱耦合传输线 NEXT / FEXT 串扰系数解析校验

模块：`src/eprjphys/solvers/em_2d_microstrip_coupled_crosstalk_fext.py`

## 模型与验证

- **控制方程**：基于单位长度 `L_m/L_s` 与 `|C_m|/C_s` 计算近端 `K_b` 与远端 `K_f` 串扰系数。
- **验证判据**：均匀介质带状线 FEXT 精确抵消（`< 1e-15`）及零耦合极限（`< 1e-15`）。
- **可信等级**：`analytical` / `verified`（弱耦合匹配端接极限）。
