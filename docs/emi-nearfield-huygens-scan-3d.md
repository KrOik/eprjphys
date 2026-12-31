# 三维 Biot–Savart 近场磁扫描平面求解器

`eprjphys.solvers.emi_nearfield_huygens_scan_3d` 采用解析直线段 Biot–Savart 公式与无限大完整参考地镜像电流法，计算矩形 PCB 电流回路上方扫描平面处的三维磁场分布 $\mathbf{H}(x, y, z_{scan})$。

- **控制方程**：直线段闭合 Biot–Savart 积分 + 镜像电流（$z_{img} = -2 h_{gnd}$）
- **验证项**：回路中心轴向 $H_z$ 与解析闭式解相对误差 `< 1e-12`、参考地间距减小引起的单调磁屏蔽衰减
- **可信度**：`verified`（准静态近场；不含有限参考地边缘绕射）
