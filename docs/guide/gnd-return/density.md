# 22.5 电流密度剖面

## 22.5.1 切换电流密度剖面核查局部拥挤尖峰

1. 点击卡片右上角的 **「电流 |J(s)|」** 按钮，切换纵轴为面电流密度幅值（`A/mm²`）。
2. 检查沿同一路径距离 `s (mm)` 上是否存在明显凸起的高频电流密度波峰，并与电位剖面中的陡升台阶位置交叉印证。

<!-- docs-media:begin id="gnd_views_quad_split_impedance:quad_result" -->
![四组联动曲线组3地弹与组4空间剖面卡片](../assets/gnd-return/gnd-view-quad-linked-step-result.png)
<!-- docs-media:end -->

## 22.5.2 对照二维回流场图采样虚线定位版图坐标

1. 在左侧 [频域二维回流场图](field-map-and-virtual-via.md) 的 **「场图设置」** 中确认已勾选 **「端口」** 显示项，此时画布上以虚线绘制从攻击源（`s = 0 mm`）延伸至目标敏感端（`s = L mm`）的空间采样轨迹。
2. 按空间剖面曲线上读取的瓶颈距离值 $s$，沿二维画布上的虚线测量定位到具体的窄铜颈、跨分割槽或密集反焊盘瓶颈区。

<!-- docs-media:begin id="gnd_views_noise_spatial_matrix:g4_overview" -->
![空间剖面与耦合矩阵主区页签入口对照](../assets/gnd-return/view-spatial-and-matrix.png)
<!-- docs-media:end -->

相关教程 · [22.4 空间电位](view-spatial-and-matrix.md)
