# 灵敏度驱动多去耦电容 PDN 阻抗优化

模块：`src/eprjphys/solvers/pdn_decap_closed_loop_opt.py`

## 控制方程与方法

- 含 VRM 阻抗、平面扩展电感与标准 MLCC 库（显式 `C, ESR, ESL`），按极小极大贪心灵敏度自动选型去耦电容压制最坏 `|Z_pdn(f)|`。

## 验证基准

- 全频段严格无源 `min Re(Z) >= 0`，导纳/阻抗互逆残差 `|Y*Z - 1| < 1e-13`。
- 优化后最坏 `|Z|` 严格下降。
- 可信度标签：`verified`（集总单节点模型，>200 MHz 腔体模态请另行复核）。
