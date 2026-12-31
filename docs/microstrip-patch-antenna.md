# 微带贴片天线腔模综合、辐射效率与温漂（`microstrip_patch_antenna.py`）

## 物理模型
- 采用矩形贴片传输线/腔模理论综合贴片宽度 $W$、有效介电常数 $\varepsilon_{r,\text{eff}}$ 与边缘延伸 $\Delta L$。
- 通过 128 点 Gauss–Legendre 数值积分计算单槽电导 $G_1$ 与互电导 $G_{12}$，解析给出 $50\,\Omega$ 凹槽馈电深度 $y_0$。
- 评估辐射/导体/介质品质因数、效率、VSWR ≤ 2 带宽及介电温漂导致的中心频移。
- **置信等级**：`cavity_confidence="verified"`（综合回代与匹配 `< 1e-12`），整机增益/带宽为 `screen_only`。
