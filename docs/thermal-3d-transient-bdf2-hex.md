# 三维 Q1 六面体 L-稳定 BDF2 瞬态热传导有限元

模块：`eprjphys.solvers.thermal_3d_transient_bdf2_hex`

采用两步 L-稳定 BDF2（Backward Euler 启动），在绝热均匀加热三维块上精确复现解析线性温升与全局热能守恒（`< 1e-12`）。
