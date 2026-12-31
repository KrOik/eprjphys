# 5.1 主界面布局 {#工作台主界面布局}

> 介绍 EprjPhys 五区工作台结构、标准版与高级版布局切换、顶部设计上下文条、解析告警条以及底部状态栏与缩放控件。

## 5.1.1 功能概述 {#功能简介}

EprjPhys 扩展工作台采用统一的五区工程界面结构。在物理预检、设计审查、硬件预检、版本与锁、质量趋势等主工作区之间切换时，顶部设计上下文条、右上角主操作按钮位置、底部引擎状态栏与右侧对象检查器保持一致的视觉与交互结构。

<!-- docs-media:begin id="interface_layout_and_inspector:overview" -->
![工作台五区布局、顶部上下文条与底部状态栏总览](../assets/interface/layout-and-inspector.png)
<!-- docs-media:end -->

> 图中依次标出：`①` 左侧 `48 px` 导航栏（9 个工作区与底部「规则」入口）、`②` 顶部 `36 px` 设计上下文条、`③` `32 px` 工作区工具栏与右对齐主操作按钮、`④` 右侧可折叠对象检查器、`⑤` 底部 `22 px` 状态栏与界面缩放控件。

## 5.1.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 位置 | 说明 |
| --- | --- | --- |
| **打开工作台面板** | `顶部菜单 → EprjPhys → 打开面板` | 在嘉立创 EDA 专业版中唤起工作台主界面 |
| **返回 PCB 画布** | 工作台右上角 → 返回 PCB | 隐藏工作台并保留当前工作区。再次从顶部 EprjPhys 菜单打开面板即可继续。标题栏的 × 会关闭窗口 |
| **切换工作台布局** | `底部状态栏 → 设置 → 工作台布局` | 在 `标准版（默认）` 与 `高级版（原有布局）` 之间切换，点击「保存并连接」后按所选布局更新各工作区视图 |
| **界面缩放调节** | `底部状态栏右侧 → − / 100% / +` | 对应快捷键 `Ctrl+-`、`Ctrl+0` 与 `Ctrl++` |

## 5.1.3 操作步骤 {#操作步骤}

### 5.1.3.1 选择标准版或高级版工作台布局 {#第一步-选择标准版或高级版工作台布局}

1. 点击底部状态栏最右侧的 **「设置」**，在 **「工作台布局」** 下拉框中选择 **`标准版（默认）`** 或 **`高级版（原有布局）`**，点击 **「保存并连接」**。
2. **标准版**按当前任务收拢次级页签，优先展示画布与主要结果表，右侧对象检查器默认折叠并在选中条目后展开；**高级版**保持多栏平铺展示。切换布局模式时保留当前已加载的 PCB 数据与求解缓存。

| 工作区名称 | 标准版附加信息展开位置 |
| --- | --- |
| <svg data-icon="thermal" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13 13.5V5a3 3 0 0 0-6 0v8.5a5 5 0 1 0 6 0ZM10 8v9m7-12h3m-3 4h2m-2 4h3M9 17a1 1 0 1 0 2 0 1 1 0 1 0-2 0"/></svg> **物理预检** | 从 [问题总览视图](../physics/tab-overview.md) 查看问题清单，或从顶栏「专项分析 ▾」进入各专项页签 |
| <svg data-icon="review" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 5H5a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h3m8 0h3a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-3M12 2v20M7 9v5m10-4v5"/></svg> **设计审查** | 在「对比设置」调整位移容差与图层筛选条件 |
| <svg data-icon="signoff" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 2 4 5v6q0 7 8 11 8-4 8-11V5ZM8 12l3 3 5-6"/></svg> **硬件预检** | 在「签核总览」查看阻断项，或切换至「关键指标」「单项检查」「流程说明」 |
| <svg data-icon="versions" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 8v8m3 3q9 0 9-10M3 5a3 3 0 1 0 6 0 3 3 0 1 0-6 0M3 19a3 3 0 1 0 6 0 3 3 0 1 0-6 0M15 6a3 3 0 1 0 6 0 3 3 0 1 0-6 0"/></svg> **版本与锁** | 点击「分支与标签」展开侧栏，单击历史提交查看快照摘要 |
| <svg data-icon="analytics" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 3v17h18M6 14l5-6 4 3 6-7m-5 0h5v5"/></svg> **质量趋势** | 在「指标趋势」与「版本对比」视图间切换 |
| <svg data-icon="return" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 3v6M3 9h12M5 12h8M7 15h4M15 4a8 8 0 0 1-1 16H5m3-3-3 3 3 3"/></svg> **地回流** | 在「求解设置」配置扫频参数，展开场图后从「场图设置」调整色标与回放 |
| <svg data-icon="topology" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 9h6v6H2zM16 2h6v6h-6zM16 16h6v6h-6zM8 12h4V5h4m-4 7v7h4"/></svg> **板级拓扑** | 搜索或点选器件查看详情，或点击「通路与器件」展开目录列表 |
| <svg data-icon="silk" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 21h18M4 17v-2a3 3 0 0 1 3-3h2c2-2-1-4-1-6a4 4 0 1 1 8 0c0 2-3 4-1 6h2a3 3 0 0 1 3 3v2Z"/></svg> **丝印标识** | 在预览区右侧切换「放置」「矢量转换」「来源与记录」 |
| <svg data-icon="port" viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 3v5m6-5v5M2 8h12v2a6 6 0 0 1-12 0ZM8 16v1a4 4 0 0 0 4 4h4a4 4 0 0 0 4-4V8"/></svg> **滤波与端口防护** | 在「响应曲线」与「电路原理图」间切换；端口防护区可查看推荐器件与版图要点 |

### 5.1.3.2 核对顶部设计上下文条状态 {#第二步-核对顶部设计上下文条状态}

<!-- docs-media:begin id="interface_layout_and_inspector:context_bar" -->
![顶部设计上下文条 7 个状态位特写](../assets/interface/layout-and-inspector-step-controls.png)
<!-- docs-media:end -->

从左至右查看顶部 `36 px` 设计上下文条，可确认当前分析绑定的工程版本与物理工况：

1. **工程连接按钮**：未绑定本地目录时显示 `未连接工程` 或 `连接工程…`，绑定后显示工程名称；单击打开工程连接与设置抽屉。
2. **板卡与铜层数**：例如 `立创·DAPLINK仿真下载器 · 4层`，指示当前加载的 PCB 文档名称与总铜层数。
3. **当前分支与修订号**：例如 `HEAD` 或 `main @a1b2c3d*`，指示硬件版本控制分支、短提交标识与未提交改动标记。
4. **对比基线**：默认显示 `基线 未选`，选定对比版本后显示 `对比 A <基线名>`，供设计审查与质量趋势模块引用。
5. **求解工况摘要**：例如 `工况 0.5 A · 3.3 V · 25 °C`，展示当前生效的总电流、标称电压与环境温度。
6. **二进制协作锁状态**：显示 `未加锁`、`<协作者> 持有` 或 `锁冲突`。
7. **画布变更提示**：当宿主 PCB 画布发生图元编辑后显示 **`⚠ 画布已变更`**，提示重新执行 **「全板体检」**（高级版为 **「同步并检查」**）以同步新几何。

<span id="第三步-查看解析告警条与调整底部状态栏缩放"></span>

- [5.2 界面缩放](zoom.md)

## 5.1.4 参数说明 {#参数与界面说明}

### 5.1.4.1 五区界面结构说明 {#五区界面结构说明}

| 界面区域 | 界面位置与尺寸 | 功能说明 |
| --- | --- | --- |
| **左侧导航栏** | 面板最左侧（宽 `48 px`） | 切换 5 个主工作区、4 个全宽工作台以及底部的全局 **「规则」** 弹窗（带动态告警计数角标） |
| **顶部上下文条** | 面板顶部（高 `36 px`） | 汇总工程绑定、板卡层数、分支修订、对比基线、求解工况、协作锁与画布变更标记 |
| **工作区工具栏** | 主内容区上方（高 `32 px`） | 左侧展示当前工作区名称与说明，右侧放置次级菜单与主操作按钮 |
| **主视口与结果表** | 面板中央区域 | 上方渲染二维热图、对比画布或曲线图，下方承载分类数据表（支持拖拽分隔条调整比例，双击分隔条恢复默认高度） |
| **右侧对象检查器** | 面板右侧（宽 `320–360 px`） | 展示当前网络汇总指标或所选图元的判定凭据、优化建议与定位按钮，详见 [右侧对象检查器](object-inspector.md) |
| **底部状态栏** | 面板最下方（高 `22 px`） | 展示引擎状态胶囊、构建标识、内存缓存统计、计算进度条、缩放按钮与 **「设置」** 入口 |

<span id="底部状态栏控件说明"></span>

- [5.2 界面缩放](zoom.md)

## 5.1.5 结果解读 {#结果解读与导出联动}

### 5.1.5.1 配置建议 {#结果分析与配置建议}

- **左侧导航栏动态角标**：导航图标右上角的数字角标反映对应工作区当前检出的待核查问题数、签核阻断项数或未提交变更数，便于评估哪些模块仍需复核。
- **顶部 `⚠ 画布已变更` 标记**：表示宿主编辑器内的 PCB 走线、铺铜或过孔在最近一次同步之后发生了变动，当前热图与报表对应旧版几何快照；建议在读取导出报告或执行写板补丁前重新运行一次同步检查。
- **全宽工作台自适应空间**：切换至地回流（`Alt+6`）、板级拓扑（`Alt+7`）、丝印标识（`Alt+8`）或滤波与端口防护（`Alt+9`）四个独立工作台时，主内容区自动扩展至全宽区域，为频域多子图、拓扑连接图与丝印仿真画布提供完整视口。

## 5.1.6 常见问题 {#注意事项与常见问题}

> [!TIP]
> 在入门熟悉阶段或常规单屏画板时，使用默认的 **「标准版」** 布局可减少同屏控件密度；需要同时平铺比对多张专项子表时，可在「设置」中切换至 **「高级版」**。

<details>
<summary><strong>Q：切换标准版与高级版布局后，刚才算完的热力图需要重算吗？</strong></summary>

不需要。切换工作台布局仅改变前端容器的分组与展开方式，当前已同步的 PCB 快照与物理场求解结果均保留在内存中。
</details>

<details>
<summary><strong>Q：底部状态栏出现 <code>DEV</code> 胶囊代表什么含义？</strong></summary>

`DEV` 胶囊表示当前加载的扩展包或连接的后端引擎属于本地开发或内部测试构建（版本号通常带有 `-dev` 后缀），用于同正式签名发行版区分，不影响本地确定性求解功能。
</details>

---

## 5.1.7 相关教程 {#相关教程}

- [5.3 对象检查器](object-inspector.md)
- [6.1 连接在线工程](connect-and-sync.md)
- [5.4 面板偏好设置](panel-preferences.md)
- [7.1 查看引擎状态](engine-modal.md)
- [3.3 常用快捷键](../getting-started/shortcuts.md)
