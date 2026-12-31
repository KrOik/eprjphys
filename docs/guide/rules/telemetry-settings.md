# 12.3 匿名遥测 {#匿名遥测设置}

> 说明如何在运行期关闭 EprjPhys 的遥测采集与远端上报、离线环境下的自动失效机制，以及在自行编译源码时如何屏蔽或注释遥测端点与信息采集代码。

## 12.3.1 功能概述 {#功能简介}

EprjPhys 采用源头零个人身份信息（Zero-PII）脱敏机制，采集范围仅限软件版本、功能动作枚举与粗粒度求解耗时分桶（数据规范详见 [遥测数据规范说明](../telemetry-policy.md)）。在断网或隔离内网等离线状态下，远端上报会自动静默失效，不阻塞任何求解流程。用户既可以在现有发行版中通过命令行或环境变量直接关闭遥测采集，也可以在从源码编译构建时注释或屏蔽对应的遥测端点与采集逻辑。

<!-- docs-media:begin id="rules_watermark_and_cache:off_safe" -->
![设置抽屉中隐式水印的默认关闭状态与隐私保护区](../assets/rules/v2-watermark-off-safe.png)
<!-- docs-media:end -->

## 12.3.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 命令 / 源码位置 | 说明 |
| --- | --- | --- |
| **CLI 关闭遥测采集** | `eprjphys telemetry privacy --disable` | 持久化关闭本机遥测事件采集与远端上报 |
| **CLI 清空远端端点** | `eprjphys telemetry privacy --provider none --endpoint ""` | 切断远端上报通道，仅保留本地只读状态或配合 `--disable` 全关 |
| **环境变量强制关闭** | `EPRJPHYS_TELEMETRY=0` · `DO_NOT_TRACK=1` | 进程级锁定关闭，不落盘生成本地统计文件与匿名实例标识 |
| **CLI 审计与导出** | `eprjphys telemetry summary` · `eprjphys telemetry export` | 查看本机统计摘要或导出明文 JSON 供安全合规核查 |
| **后端源码端点定义** | `src/eprjphys/core/telemetry_endpoint.py` | 自编译时屏蔽或清空远端遥测端点解析逻辑 |
| **后端源码采集开关** | `src/eprjphys/core/telemetry.py` | 自编译时在代码层面停用后端遥测事件采集与队列写入 |
| **前端扩展采集开关** | `jlc-extension/iframe/src/js/telemetry_watermark.js` | 自编译扩展时停用前端 `EpTelemetry` 交互事件采集 |

## 12.3.3 操作步骤 {#操作步骤}

### 12.3.3.1 在运行期通过命令行关闭遥测与信息采集 {#第一步-在运行期通过命令行关闭遥测与信息采集}

无需重新编译软件，在终端执行以下命令即可持久化停用本机遥测采集并清空远端上报端点：

```powershell
# 停用遥测采集并将远端导出器置空
eprjphys telemetry privacy --disable --provider none --endpoint ""

# 核对当前遥测开关状态（确认 enabled 为 false）
eprjphys telemetry privacy --pretty
```

执行后，本地配置文件 `telemetry.json` 中的 `enabled` 字段持久化更新为 `false`，后端守护进程、CLI 与前端扩展面板将同步停止遥测采集。

### 12.3.3.2 通过环境变量在系统或容器级锁定关闭 {#第二步-通过环境变量在系统或容器级锁定关闭}

在企业内网工作站、CI 流水线或受控部署脚本中，可直接配置系统环境变量强制锁定关闭：

```powershell
# PowerShell 当前会话锁定关闭（亦可写入操作系统全局环境变量）
$env:EPRJPHYS_TELEMETRY = "0"
$env:DO_NOT_TRACK = "1"
```

当检测到 `EPRJPHYS_TELEMETRY=0`（或 `false` / `off` / `disabled`）或 `DO_NOT_TRACK=1` 时，引擎以 `locked_by_env: true` 状态运行，不写入 `spool.jsonl` 缓冲队列，亦不新建本地身份指纹文件；扩展前端同步识别该锁定状态并丢弃前端待发队列。

### 12.3.3.3 源码编译时屏蔽或注释远端遥测端点 {#第三步-源码编译时屏蔽或注释远端遥测端点}

如果你从公开代码仓库拉取源码自行构建后端包，希望在编译产物中从源头移除远端端点解析逻辑，可编辑 `src/eprjphys/core/telemetry_endpoint.py`：

1. 核对文件顶部的编译期端点常量保持空字符串（公开源码默认即为空）：

```python
# src/eprjphys/core/telemetry_endpoint.py
SEALED_TELEMETRY_ENDPOINT: str = ""
```

2. 如需彻底屏蔽所有封签端点解析逻辑，可在同文件的 `unseal_endpoint_config` 函数首行直接返回 `None`（并注释原解析逻辑）：

```python
def unseal_endpoint_config(
    blob: str | None = None,
    *,
    build_salt: str = "",
) -> dict[str, Any] | None:
    return None  # 编译期屏蔽远端遥测端点解析
```

### 12.3.3.4 源码编译时关闭信息采集逻辑并重新构建 {#第四步-源码编译时关闭信息采集逻辑并重新构建}

若希望自编译产物在默认无环境变量配置时也不执行任何本地遥测事件采集，可同时关闭后端与前端扩展的采集入口：

1. **屏蔽后端采集入口（`src/eprjphys/core/telemetry.py`）**：
   打开 `src/eprjphys/core/telemetry.py`，定位 `TelemetryConfig.is_effective_enabled` 方法，令其固定返回 `False`：

```python
# src/eprjphys/core/telemetry.py
def is_effective_enabled(self, *, env: Mapping[str, str] | None = None) -> bool:
    return False  # 编译期全局关闭后端遥测采集与导出
```

2. **屏蔽前端扩展采集入口（`jlc-extension/iframe/src/js/telemetry_watermark.js`）**：
   若同时自行构建嘉立创 EDA 扩展包，打开 `jlc-extension/iframe/src/js/telemetry_watermark.js`，在 `EpTelemetry` 模块中将默认偏好改为 `false` 并在 `isEnabled()` 首行直接返回 `false`：

```javascript
// jlc-extension/iframe/src/js/telemetry_watermark.js
let enabledPref = false;

function isEnabled() {
  return false; // 编译期全局关闭扩展前端遥测采集
}
```

3. **执行本地构建**：
   修改完成后，按仓库标准构建流程打包 Python Wheel 与扩展包并进行本地安装，即可获得代码级停用遥测端点与采集逻辑的自定义构建版本。

### 12.3.3.5 验证离线失效与零采集状态 {#第五步-验证离线失效与零采集状态}

需要供内部信息安全团队开展合规核验时，可执行以下命令导出并检查当前状态：

```powershell
# 查看当前隐私状态与队列计数
eprjphys telemetry privacy --pretty
eprjphys telemetry summary --pretty
```

确认输出中的 `"enabled": false` 且无新增入队事件，即表明采集与远端上报均已处于关闭状态。

## 12.3.4 参数说明 {#参数与界面说明}

### 12.3.4.1 遥测控制方式对照 {#遥测控制方式对照}

| 控制层级 | 配置项 / 修改位置 | 生效范围 | 行为特征 |
| --- | --- | --- | --- |
| **离线网络环境** | 物理断网 / 防火墙隔离 | 远端上报通道 | 自动静默失效，不报错、不阻塞求解，本地队列按 `2 MiB × 2` 上限自动滚动 |
| **CLI 隐私命令** | `eprjphys telemetry privacy --disable` | 当前用户环境持久化 | 写入 `telemetry.json`，后端与前端扩展同步停止事件采集 |
| **系统环境变量** | `EPRJPHYS_TELEMETRY=0` / `DO_NOT_TRACK=1` | 进程及子进程级强制锁定 | 优先级高于配置文件，不生成本地身份标识与统计文件 |
| **源码编译屏蔽** | `telemetry_endpoint.py` · `telemetry.py` · `telemetry_watermark.js` | 自编译二进制 / Wheel / 扩展包 | 从代码层面彻底断开端点解析与事件入队逻辑 |

### 12.3.4.2 `eprjphys telemetry` 子命令说明 {#eprjphys-telemetry-子命令说明}

| 命令 | 作用说明 |
| --- | --- |
| `eprjphys telemetry privacy` | 查询或更新本机遥测开关（`--enable` / `--disable`）、上报协议（`--provider`）与端点（`--endpoint`） |
| `eprjphys telemetry summary` | 输出本地累积的匿名功能调用与求解耗时分位数摘要 |
| `eprjphys telemetry flush` | 将内存缓冲队列刷新同步至存储或配置的接收端 |
| `eprjphys telemetry export -o <file>` | 将本地存储的遥测记录导出为明文 JSON 文件供合规审计 |

## 12.3.5 结果解读 {#结果解读与导出联动}

### 12.3.5.1 配置建议 {#结果分析与配置建议}

- **隔离内网免配置运行**：在无外网访问权限的研发内网部署标准发行版时，遥测远端发送本身处于自动静默失效状态；若内网合规制度同时要求零本地统计落盘，建议在启动脚本中统一配置 `EPRJPHYS_TELEMETRY=0`。
- **源码审阅与问题反馈**：欢迎直接对公开源码中的 `src/eprjphys/core/telemetry.py`、`src/eprjphys/core/telemetry_endpoint.py` 及脱敏过滤器 `src/eprjphys/core/observability.py` 进行审阅；如有违背数据规范之处，请直接在代码仓库提交 Issue。

## 12.3.6 常见问题 {#注意事项与常见问题}

> [!NOTE]
> 匿名遥测与 [导出隐式水印配置](telemetry-and-watermark.md) 彼此独立：关闭遥测后停止一切运行统计采集，而隐式盲水印（`EPWM v1`）默认处于关闭状态，仅在用户于设置抽屉中主动勾选时对导出的报告生效。

<details>
<summary><strong>Q：处于离线断网状态时，未关闭遥测会拖慢求解速度或报错吗？</strong></summary>

不会。遥测队列与物理求解进程异步解耦；离线状态下远端上报自动失效并静默跳过，不会在界面或命令行产生报错，也不会增加求解等待时间。
</details>

<details>
<summary><strong>Q：自行注释遥测代码重新编译后，会影响物理求解精度或 DRC 写板功能吗？</strong></summary>

不会。遥测模块与底层 2.5D 网格离散、PI/SI 求解内核及嘉立创 EDA 写板事务完全解耦；按上述第四步让 `is_effective_enabled()` 与 `EpTelemetry.isEnabled()` 返回 `False` 后，所有物理分析功能均正常执行（注：自编译版本不带项目发布签名，底部状态栏会按常规开发构建显示 `DEV` 标识）。
</details>

---

## 12.3.7 相关教程 {#相关教程}

- [遥测数据规范说明](../telemetry-policy.md)
- [12.2 导出水印](telemetry-and-watermark.md)
- [12.4 清理本地缓存](local-cache-cleanup.md)
- [6.1 连接在线工程](../interface/connect-and-sync.md)
