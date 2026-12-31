# 高速信号换层回流缝合孔间距评估（`return_via_spacing.py`）

## 物理模型

- **腔体保护最大间距准则**：$s_{\max} = c_0 / (D \cdot f_{\max} \sqrt{\varepsilon_r})$（默认 $D = 10$，即 $\lambda_{\text{diel}}/10$）。
- **Grover/Neumann 并联回流环路电感**：构建信号孔与圆周对称分布的 $N$ 个回流缝合孔构成的 $(1+N)\times(1+N)$ 部分电感矩阵（严格校验正定性），经约简矩阵求逆得到精确并联分流环路电感 $L_{\text{loop}}$ 与过渡 `-3 dB` 带宽 $f_{\text{3dB}} = Z_0 / (\pi L_{\text{loop}})$。
- **实板审计**：`board_return_via_spacing_audit` 遍历目标网络全部过孔，检索最近地过孔距离并量化补充缝合孔前后的环路电感改善。

## 适用边界

- 忽略反焊盘电容及参考平面开槽影响，严格标记 `confidence_level="screen_only"`。
