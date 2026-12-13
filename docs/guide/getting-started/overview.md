# 简介、支持格式与安装启动

> 了解 EprjPhys 的定位、支持的 EDA 格式与本机环境安装方法。

## 功能简介

**EprjPhys** 是面向嘉立创 EDA 专业版与 KiCad 的本地确定性板级物理预检优化工具。它在底层 EDA 几何与上层工程师 / AI Agent 之间提供纯确定性物理计算能力，不依赖云端或大模型即可离线独立运行。

## 支持格式与运行边界

| 格式 / 平台 | 读取分析 | 虚拟 What-If / 试算 | 事务化写板（补孔 / 缝合） |
| --- | --- | --- | --- |
| **嘉立创 EDA 专业版（扩展内当前 PCB）** | 支持 | 支持 | 支持（DRC 门控 + `Ctrl+Z` 撤销） |
| **嘉立创本地工程（`.eprj3`）** | 支持 | 支持 | 支持（需本机 `lceda-pro` CLI） |
| **嘉立创打包文件（`.epro2` / `.epcb2`）** | 支持 | 支持 | 建议在编辑器内通过扩展应用 |
| **KiCad（`.kicad_pcb`）** | 支持 | 支持 | 严格只读，不写入 |

## 安装与启动步骤

### 第一步：安装本地 Python 求解引擎

```powershell
# 基础开发环境（Python 3.11+，uv 管理）
uv sync --extra dev

# 如需启用完整有限元与加速求解栈（scikit-fem / pyamg / pyclipper）
uv sync --extra dev --extra fem
```

### 第二步：执行环境自检与标定

```powershell
# 检查求解栈与 lceda-pro CLI 可用性
uv run eprjphys kit preflight

# 运行内置 1 oz 铜条解析解 vs FVM 数值解对照标定
uv run eprjphys kit calibrate
```

### 第三步：启动本地守护进程并安装扩展

1. 启动单实例本地引擎守护进程（仅监听本机回环 `127.0.0.1:49620`）：
   ```powershell
   uv run eprjphys engine ignite --host 127.0.0.1 --port 49620
   uv run eprjphys engine vitals
   ```
2. 在嘉立创 EDA 专业版扩展管理器中导入已构建的 `.eext` 扩展包，重启后即可在顶部菜单看到 **`EprjPhys`** 入口。

## 注意事项与常见问题

> [!NOTE]
> 本地引擎默认仅绑定 `127.0.0.1`，且停止接口受 `X-EprjPhys-Control: stop` CSRF 保护，不会向局域网或公网暴露工程数据。

- **Q：如何停止后台守护进程？**  
  A：在终端执行 `uv run eprjphys engine park`，或在扩展底部状态栏打开「引擎管理」点击停止。

---

## 相关教程

- [快速上手：5 分钟完成首次物理预检](quickstart.md)
- [快捷键与菜单速查](shortcuts.md)
- [完整教程目录](../SUMMARY.md)
