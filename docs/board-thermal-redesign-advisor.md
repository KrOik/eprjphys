# 实板三维体素热改版闭环建议服务

模块：`eprjphys.services.board_thermal_redesign_advisor`（CLI：`multiphysics_cli redesign`）

在真实 `.epro2` / `.eprj3` PCB 上执行基线三维体素热求解，定位热点体素与最近位号，并对 2 oz 覆铜、强迫风冷（35 W/(m²·K)）与联合方案逐一真实重算排序。
