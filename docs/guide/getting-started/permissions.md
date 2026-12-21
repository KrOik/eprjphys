# 2.3 授予插件权限

## 2.3.1 开启外部交互权限

1. 扩展包导入后，宿主编辑器会弹出 **「安全提示」** 对话框，说明该扩展请求与外部本地服务通信，点击确认关闭提示框。

![扩展导入完成后的安全提示对话框](../assets/getting-started/install-step-security-prompt.png)

2. 在扩展管理器的已安装列表中找到 **EprjPhys**，勾选启用状态并开启 **「允许外部交互」** 权限开关，使扩展面板能够访问本机 `http://127.0.0.1:49620` 求解器接口。

![在扩展管理器中为 EprjPhys 开启允许外部交互权限](../assets/getting-started/install-step-external-perm.png)

相关教程 · [2.2 安装扩展插件](install-and-menu.md)
