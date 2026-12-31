# 30.5 生成 CI 模板 {#持续集成流水线模板生成}

> 在硬件预检工作空间或命令行中一键生成 `eprjphys.yaml` 声明式项目签核配置，以及适配 GitHub Actions、Gitea Actions、Woodpecker 与 GitLab CI 的自动化流水线 YAML 工作流模板。

## 30.5.1 功能概述 {#功能简介}

**持续集成流水线模板生成** 用于快速初始化工程根目录的声明式签核清单（`eprjphys.yaml`）与主流代码托管平台的 CI 工作流文件，将本地硬件预检规则纳入自动化仓库门禁：

- **交互式模板预览抽屉**：在 **「签核」** 工作空间通过 **「更多 ▾ → 生成 CI 配置模板」** 展开模板抽屉，无需预先跑完本地签核即可随时预览、复制与下载配置文件；
- **多平台工作流适配**：支持一键下载 `eprjphys.yaml` 项目清单，以及适配 **GitHub Actions**、**Gitea Actions**、**Woodpecker CI**、**GitLab CI** 等平台的流水线 YAML 文件；
- **CLI 脚手架初始化**：支持通过 `eprjphys ci init` 在硬件工程仓库根目录直接写入签核配置与 CI 工作流目录结构。

<!-- docs-media:begin id="signoff_pipeline_and_reports:ci_templates" -->
![更多菜单中的生成 CI 配置模板入口特写](../assets/signoff/reports-and-ci-templates-step-action.png)
<!-- docs-media:end -->

> 图中特写标出：`①` 工具条「重新预检」次按钮、`②` 「更多 ▾ → 流水线模板 → 生成 CI 配置模板」入口。

## 30.5.2 功能入口 {#功能入口}

| 入口方式 | 路径 / 命令 | 说明 |
| --- | --- | --- |
| **扩展界面（模板抽屉）** | `左侧导航栏 → 签核 → 工具条「更多 ▾」→「生成 CI 配置模板」` | 快捷键 `Alt+3`，展开页面下方的 CI 流水线配置模板抽屉 |
| **CLI（仓库初始化）** | `eprjphys ci init [--board-path <板文件>]` | 在当前工程目录生成 `eprjphys.yaml` 与平台 CI 工作流模板 |
| **HTTP 服务接口** | `POST /api/v1/ci/templates` | 由本地守护进程返回项目配置与多平台工作流模板文本 |

## 30.5.3 操作步骤 {#操作步骤}

### 30.5.3.1 在签核工作空间打开 CI 配置模板抽屉 {#在签核工作空间打开-ci-配置模板抽屉}

1. 按 `Alt+3` 进入 **「签核」** 工作空间。
2. 点击顶部工具条右侧 **「更多 ▾」** 按钮，在下拉菜单底部的 **「流水线模板」** 分组中点击 **「生成 CI 配置模板」**（右侧标识为 `配置`）。
3. 页面下方展开 **「CI 流水线配置模板」** 卡片抽屉，顶部横幅提示已生成 `eprjphys.yaml` 与流水线配置模板。

<!-- docs-media:begin id="signoff_pipeline_and_reports:more_menu" -->
![硬件预检界面与展开的 CI 配置模板操作入口](../assets/signoff/reports-and-ci-templates.png)
<!-- docs-media:end -->

### 30.5.3.2 下载项目配置与平台工作流 {#下载项目配置与平台工作流}

在展开的 **「CI 流水线配置模板」** 抽屉中按目标平台获取文件：

1. **审阅 YAML 预览区**：抽屉中部代码框展示自动生成的 `eprjphys.yaml` 声明式配置内容（前 3000 字符预览，涵盖板文件路径、签核目标档位、S3 电热/阻抗判定线与 S4 几何/BOM 规则模板）。
2. **获取 `eprjphys.yaml` 项目配置**：
   - 点击 **「复制项目配置」** 将完整 `eprjphys.yaml` 文本复制至系统剪贴板；
   - 或点击 **「下载项目配置」** 将文件保存为本地 `eprjphys.yaml`，并放置于硬件工程仓库根目录。
3. **下载目标 CI 平台工作流文件**：点击抽屉操作栏对应的平台工作流下载按钮（如 **「下载 GitHub Actions (eprjphys-ci.yml)」**、**「下载 Gitea Actions (...)」**、**「下载 Woodpecker (...)」** 或 **「下载 GitLab CI (...)」**），将下载的 `.yml` 文件放入仓库对应的工作流目录（例如 `.github/workflows/` 或 `.gitea/workflows/`）。
4. 下载完成后，点击抽屉右上角 **「收起」** 折叠面板以释放主视图空间。

### 30.5.3.3 使用 CLI 初始化仓库流水线脚手架 {#使用-cli-初始化仓库流水线脚手架}

在本地终端进入硬件工程仓库根目录后，可通过 `ci init` 命令一键写入配置文件并本地试跑验证：

```powershell
# 1. 根据指定板文件在当前目录初始化 eprjphys.yaml 与 CI 工作流模板
eprjphys ci init --board-path daplink.epro2

# 2. 在本地模拟 CI Runner 执行快速预检门禁
eprjphys ci run daplink.epro2 --manifest eprjphys.yaml --target pr-fast

# 3. 在发布分支或 Tag 触发时执行完整投板终审并归档报告
eprjphys ci run daplink.epro2 --manifest eprjphys.yaml --target tapeout-signoff --out-dir ci-artifacts
```

## 30.5.4 参数说明 {#参数与界面说明}

### 30.5.4.1 CI 流水线配置模板抽屉控件说明 {#ci-流水线配置模板抽屉控件说明}

| 控件名称 | 输出内容 | 用途说明 |
| --- | --- | --- |
| **复制项目配置** | 剪贴板 UTF-8 YAML 文本 | 复制完整 `eprjphys.yaml` 声明式硬件预检清单 |
| **下载项目配置** | `eprjphys.yaml` | 保存工程根目录签核配置文件，定义签核目标、S3 物理阈值、S4 几何 BOM 约束与豁免项 |
| **下载 `<平台>` (`<文件名>.yml`)** | 平台工作流 YAML 文件 | 按后端模板列表动态生成 GitHub Actions、Gitea Actions、Woodpecker 或 GitLab CI 流水线脚本 |
| **YAML 预览区** | 只读代码块 | 展示 `eprjphys.yaml` 模板结构与默认规则段落预览 |
| **收起** | 视图折叠按钮 | 收起模板抽屉并保留当前已拉取模板缓存 |

### 30.5.4.2 常用平台工作流存放路径对照 {#常用平台工作流存放路径对照}

| 持续集成平台 | 推荐工作流存放路径 | 典型触发时机建议 |
| --- | --- | --- |
| **GitHub Actions** | `.github/workflows/eprjphys-ci.yml` | Pull Request 运行 `pr-fast`，`main` 分支与 `v*` 标签运行 `tapeout-signoff` |
| **Gitea Actions** | `.gitea/workflows/eprjphys-ci.yml` | Pull Request 与推送事件分层触发预检与终审 |
| **Woodpecker CI** | `.woodpecker.yml` 或 `.woodpecker/eprjphys-ci.yml` | 私有化自托管硬件仓库提交与标签流水线触发 |
| **GitLab CI** | `.gitlab-ci.yml` | Merge Request 阶段运行规则校验并归档 JUnit XML 测试报告 |

## 30.5.5 结果解读 {#结果解读与导出联动}

- **与图形化规则编辑器联动**：下载 `eprjphys.yaml` 放入工程根目录并完成工程目录绑定后，在 **「签核」** 工作空间点击 **「编辑项目规则」** 修改的 S4 几何/BOM 规则与签核判定线会与该配置文件保持协同；流水线运行产出的各类报告格式说明参见 [硬件预检报告导出](reports-and-ci-templates.md)。
- **结果分析与配置建议**：
  - **按研发阶段分层配置 CI 目标**：日常分支提交与 Pull Request 建议绑定 `pr-fast` 目标，快速反馈 BOM 缺失、禁布区侵入与基础几何违例；合并主干或创建打样标签（如 `v1.1.0-fab`）时绑定 `tapeout-signoff` 目标，完整覆盖 S3 电热压降、回流阻抗与 S4 制程约束。
  - **基线版本对比配置**：在 CI 工作流中如需执行 S2 语义差异对比或物理回归对比，建议在检出代码仓库时保留完整提交历史（例如 `fetch-depth: 0`），并为 `eprjphys ci run` 指定 `--repo-root .` 与 `--base-ref` 参数。

## 30.5.6 常见问题 {#注意事项与常见问题}

> [!TIP]
> **「生成 CI 配置模板」** 不依赖前置签核运行结果，新建硬件仓库初期即可直接打开抽屉生成 `eprjphys.yaml` 骨架文件并纳入版本控制。

<details>
<summary><strong>Q：收起「CI 流水线配置模板」抽屉后再次打开，是否需要重新配置工程？</strong></summary>

不需要。收起操作仅折叠抽屉视图并保留已生成的模板内容，再次点击 **「更多 ▾ → 生成 CI 配置模板」** 即可直接展开查看与下载。
</details>

<details>
<summary><strong>Q：多板卡仓库中如何为不同单板指定各自的签核规则？</strong></summary>

可在仓库中为不同单板维护独立的清单文件（例如 `eprjphys-mainboard.yaml` 与 `eprjphys-sensor.yaml`），并在 CI 工作流脚本中通过 `eprjphys ci run <板文件> --manifest <对应清单.yaml>` 分别调用核验。
</details>

---

## 30.5.7 相关教程 {#相关教程}

- [30.1 签核流水线](pipeline-and-stages.md)
- [30.4 导出预检报告](reports-and-ci-templates.md)
- [33.1 命令行参考](../automation/cli-reference.md)
- [31.1 管理分支](../versions/repo-branches-snapshots.md)
