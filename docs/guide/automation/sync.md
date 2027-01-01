# 34.3 工程同步故障

## 34.3.1 检查引擎连接

<details>
<summary><strong>Q：底部状态栏提示「引擎未检测」或「本地后端未连接」应如何恢复？</strong></summary>

1. 在终端执行 `eprjphys daemon status` 核查守护进程监听状态；
2. 服务未启动时，执行 `eprjphys daemon start --host 127.0.0.1 --port 49620` 启动本地服务（首次部署请参考 [本地求解器部署](../getting-started/engine-setup.md)）；
3. 返回嘉立创 EDA 扩展界面，点击底部状态栏左侧引擎状态胶囊，在 **「本地计算引擎 → 引擎地址与远程连接」** 中确认地址为 `http://127.0.0.1:49620`（或实际自定义端口）并点击 **「检测服务」**。
</details>

<details>
<summary><strong>Q：打开扩展面板后提示「请先在嘉立创 EDA 中打开 PCB」是什么原因？</strong></summary>

请确认嘉立创 EDA 专业版当前处于激活状态的编辑标签页为 **PCB 文档**（而非起始页、原理图页或封装库页）。如需在不打开在线 PCB 画布的情况下离线分析本地 `.epro2` / `.eprj3` / `.epcb2` 文件，可在顶栏工程设置抽屉中绑定本地板文件路径或使用 CLI 命令。
</details>

<details>
<summary><strong>Q：通过 MCP 连接在线工作台时，为何仅看到后台会话或提示需要指定目标文档？</strong></summary>

后台会话支持文档识别、按需快照镜像与触发原生 DRC；若需执行画布聚焦、缩放、读取面板规则或应用布线与等长补丁，请在目标 PCB 标签页中打开 EprjPhys 预检面板。`eprjphys_workbench_peers` 返回结果中 `stale=true` 的历史标签页不作为活动目标；同时打开多块有效 PCB 文档存在选择歧义时，核对文档名称后显式传入 `target_client_id` 与 `target_document_uuid`。连接远程引擎时不会向本机注册后台会话。
</details>

相关教程 · [34.1 环境自检](troubleshooting-faq.md)
