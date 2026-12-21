# 7.2 启动守护进程

## 7.2.1 启动本机守护进程

启动后台守护进程并查询服务监听状态：

```powershell
eprjphys daemon start --host 127.0.0.1 --port 49620
eprjphys daemon status
```

![本地计算引擎连接成功并显示求解器引擎就绪状态](../assets/getting-started/install-step-engine-ready.png)

守护进程启动后，在扩展面板的「本地计算引擎」窗口点击 **「重新连接」**，状态栏切换为 **「求解器引擎就绪」** 并展示当前版本号、运行时长与客户端连接计数。

## 7.2.2 多端共享守护联动

嘉立创 EDA 扩展面板、命令行 `--engine daemon` 模式以及 `mcp stdio` 桥接进程默认共享同一本机守护进程与内存几何缓存，同一板卡跨客户端查询可复用已有计算快照。

相关教程 · [2.1 安装本地求解器](engine-setup.md)
