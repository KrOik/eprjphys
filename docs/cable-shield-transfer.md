# 电缆屏蔽层转移阻抗（Z_t）与猪尾巴引线 EMI 分析（`cable_shield_transfer.py`）

## 物理模型
采用无溢出缩放的 Schelkunoff 管状扩散公式叠加编织孔隙互感与猪尾巴端接电感：

$$Z_t(f) = R_0 \frac{\gamma t}{\sinh(\gamma t)} + j\omega M_t, \qquad Z_{\text{total}}(f) = Z_t(f) \cdot L + j\omega L_{\text{pigtail}}$$

内置 4 类典型屏蔽结构：`solid_copper`、`braid_95pct`、`braid_85pct` 与 `foil_drain`，支持自定义 $M_t$ 与 `1 nH/mm` 猪尾巴引线退化量化。

## 验证与局限
- 低频极限通过泰勒展开精确匹配直流电阻 $R_0$；高频强衰减区间采用指数缩放防止 `sinh` 溢出。
- 置信等级：`solid_copper` 为 `verified`；编织与铝箔屏蔽因工艺编织角公差标为 `screen_only`。
