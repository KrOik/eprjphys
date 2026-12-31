# 多物理场命令行工具

模块：`eprjphys.services.multiphysics_cli`

## 功能范围

提供 `benchmark`、`fixtures`、`voxel`、`voxel-transient`、`report` 等子命令，支持 `--format md|json` 输出，便于自动化回归、批量体检与工程报告生成。

## 适用边界

CLI 仅编排现有后端服务与求解器，不改变求解器自身的可信度标注与误差阈值。
