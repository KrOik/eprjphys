# 多导体耦合传输线（MTL）频域串扰与模态求解（`mtl_coupled_bus.py`）

## 物理模型与控制方程

对 $N$ 根平行均匀耦合传输线，基于频域电报方程状态空间形式：

$$\frac{d}{dz}\begin{bmatrix}\mathbf{V}(z)\\ \mathbf{I}(z)\end{bmatrix} = -\begin{bmatrix}\mathbf{0} & \mathbf{R}+j\omega\mathbf{L}\\ \mathbf{G}+j\omega\mathbf{C} & \mathbf{0}\end{bmatrix}\begin{bmatrix}\mathbf{V}(z)\\ \mathbf{I}(z)\end{bmatrix}$$

采用矩阵指数 `scipy.linalg.expm` 精确构造 $2N \times 2N$ 链矩阵 $\Phi$（自然支持对称总线简并模态），并直接转换为 $2N \times 2N$ 散射参数矩阵 $\mathbf{S}$。逐频点核验：

- **无源性**：$\sigma_{\max}(\mathbf{S}) \le 1 + 10^{-9}$
- **互易性**：$\|\mathbf{S} - \mathbf{S}^T\|_\infty \le 10^{-9}$

## 接口

- `build_microstrip_bus_rlgc(...)`：镜像法 Maxwell 电位系数矩阵 + Hammerstad–Jensen 有效介电常数 + 趋肤电阻 + 介质损耗 $\mathbf{G}=2\pi f\mathbf{C}\tan\delta$（几何估算标记 `screen_only`）。
- `solve_mtl_sparameters(R, L, G, C, *, length_m, freq_hz, z0_ohm=50.0)`
- `sweep_coupled_bus_crosstalk(freqs_hz, ...)`：输出回损、插损、`NEXT`、`FEXT`、`PSNEXT`、`PSFEXT`（dB）与模态传播速度。

## 验证与适用边界

- 独立解析核验：有耗双线耦合系统的 `S11`、`S21`、`NEXT`、`FEXT` 与奇偶模闭式解误差 $< 10^{-10}$。
- 4 线总线验证：严格满足无源性与互易性，且随线间距增大 `NEXT` 与 `PSNEXT` 单调下降。
- 适用边界：仅适用于均匀 TEM/准 TEM 平行耦合段，不含参考平面开槽、拐角及高阶模。
