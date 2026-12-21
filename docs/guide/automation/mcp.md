# 34.5 自动化故障

## 34.5.1 诊断 MCP 调用

<details>
<summary><strong>Q：调用 MCP 工具时收到 `HANDLE_CONFLICT` 错误码应如何恢复？</strong></summary>

本地板文件重新保存、工作台重新同步、缓存到期或守护进程重启后，旧版快照的 `board_ref` 与 `p_*` 补丁句柄会自动失效以防向新版板图写入过期坐标。请按原文件路径重新调用 `eprjphys_board_validate`（在线会话调用 `eprjphys_workbench_sync`），基于新返回的 `board_ref` 重新生成提案。
</details>

<details>
<summary><strong>Q：如何有序停止本机后台守护进程而不中断正在运行的求解任务？</strong></summary>

先在终端运行 `eprjphys daemon drain` 让服务停止接收新请求并等待在途计算收尾，随后运行 `eprjphys daemon stop` 通过安全控制端点释放缓存并退出进程。
</details>

---

相关教程 · [34.1 环境自检](troubleshooting-faq.md)
