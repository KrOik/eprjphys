# EprjPhys OTA 知识包接口审查与封装架构报告

> **版本**：`schema_version = 1` · **状态**：Stage 1 全量审查完成 / Stage 2 核心封装与跨层验证通过  
> **适用范围**：`src/eprjphys/core/`、`src/eprjphys/solvers/`、`src/eprjphys/report/`、`src/eprjphys/adapters/`、`src/eprjphys/server/`、`jlc-extension/`

---

## 1. Stage 1：全量 OTA 候选接口与内置目录审查清单

本节汇总对仓库全量静态规则表、器件/芯片识别字典、网络分类正则、热阻模型、层叠预设、保护/审计规则及前端目录的只读审查结果，按分层与优先级归档。

### 1.1 核心内核层（`src/eprjphys/core/`，共审查 37 个模块）

| 分类 | 模块路径 | 关键静态常量 / 规则表 | 优先级 | 典型消费者 |
| --- | --- | --- | --- | --- |
| **器件与电源芯片** | `src/eprjphys/core/power_components.py` | `_CHIPS`（30 款开关稳压器 `(VFB, fsw_hz, topology)`）、`_INTEGRATED_INDUCTOR_MODULES`（`TPS82130`）、`_ASYNC_BUCK_CHIPS`（6 款）、`_LDO`（~15 家族）、`_POWER_SWITCH`（~8 家族+中文关键词）、`_ISOLATED_VOLTAGE_CODES`（7 编码）、`parse_fixed_ldo_voltage()`、`series_model()` | **高** | `identify_converter()`, `output_voltage()`, `converter_defaults()` |
| **负载电流先验** | `src/eprjphys/core/power_draft.py` | 10 类 IC 类别正则（`_SOC_FPGA_RE`..`_LOGIC_SENSOR_RE`）、`_load_prior()` 12 档直流电流先验（2 uA–0.5 A）、`step = current * 0.5`、`slew = step * 10` | **高** | `infer_power()` |
| **拓扑与器件分类** | `src/eprjphys/core/topology_parts.py` | `_FUNCTIONS`（42 条有序 `(regex, zh_label)`）、`PASSIVES`（22 位号前缀）、`ROLES`（8 角色）、`_CONNECTOR_PREFIXES`（24）、`_DISCRETE_PREFIXES`（12）、`_CLOCK`/`_BUS`/`_USB_LANE`/`_DISPLAYPORT`/`_SUPER_SPEED` | **高** | `device_category()`, `named_bus()`, `signal_bus()` |
| **无源器件与电容模型** | `src/eprjphys/core/passive_fields.py` | `_CATALOG`（7 款 LCSC/MPN 精确 MLCC）、`_PACKAGE`（7 种 EIA 尺寸 `(esl_nH, esr_ohm, bias_depth)`）、`_METRIC`、`_TOL`、Murata/Samsung 编码解析、偏置衰减曲线 | **中高** | `capacitor_fields()`, `capacitor_derating.py`, `power_draft.py` |
| **电介质温漂与老化** | `src/eprjphys/core/component_models.py` | `_DIELECTRICS`（5 种介质 `(t_lo, t_hi, cold_ratio, hot_ratio, aging_pct_dec)`）；已有 YAML `load_library()`/`save_library()` | **中** | `CapacitorModelSpec.derate()` |
| **高速接口与均衡预算** | `src/eprjphys/core/interface_profiles.py` | `_DATA`（27 条有序接口规格 `name/standard/rate_gbps/rise_ps/zdiff_ohm/regex`）、`_RX_SEARCH`（6 项 CTLE/DFE 均衡预算） | **高** | `match_interface_profile()`, `parse_net_class()`, `readiness.py`, SI 求解器 |
| **网络分类与命名轨** | `src/eprjphys/core/net_classification.py` | 13 条编译正则（`_GROUND`, `_SUPPLY`, `_ANALOG_AUDIO`, `_CRYSTAL`, `_DEBUG_LOW_SPEED`, `_FAST` 等）、`_NAMED_RAIL_VOLTAGES`（`VBUS`/`VBAT`/`VDD_IO`） | **高** | `core/`, `solvers/`, `readiness.py` |
| **热阻封装模板** | `src/eprjphys/core/thermal_packages.py` | `_PACKAGE_TEMPLATES`（48 种 JEDEC 2R 热阻封装模板）、`_LOOKUP_INDEX`（294 个归一化别名）、32 条封装/尺寸正则 | **高** | `match_package_template()`, `get_package_template()`, 热求解器 |
| **层叠预设与板材常数** | `src/eprjphys/core/stackup_presets.py` | `STACKUP_PRESETS`（108 套：98 FR-4、5 铝基板、5 FPC）、`PREPREG_SPECS`（6）、`JLC_OUTER_CU_MM`/`JLC_INNER_CU_MM`、14 项介电/导热常数 | **高** | `get_stackup_preset()`, `detect_stackup_preset()`, `apply_stackup_preset()` |
| **布局限制阈值** | `src/eprjphys/core/layout_limits.py` | `DEFAULT_LAYOUT_LIMITS`（17 项 `LayoutLimit`）+ `_LAYOUT_LIMIT_META`；已有 `_ActiveLayoutLimits` 代理与 `ContextVar` | **高** | `LAYOUT_LIMITS`, `resolve_layout_limits()`, `use_layout_limits()` |
| **其他核心候选（Tier-2）** | `device_fields.py`, `intent.py`, `pinout.py`, `topology.py`, `commutation.py`, `dc_precheck.py`, `performance_mode.py`, `accuracy_catalog.py` | BOM 别名字典（25 项）、`_REGULATOR_KIND_ALIASES`、差分后缀对（8 对）、`EnvelopePolicy` 默认值、大图性能模式阈值（500k 网格 / 6 层 / 15k 图元 / 300 网络） | **中低** | 见第 6 节延后清单 |

### 1.2 求解器、报告、适配器与服务端（`solvers/`、`report/`、`adapters/`、`server/`）

| 分类 | 模块路径 | 关键静态常量 / 规则表 | 优先级 |
| --- | --- | --- | --- |
| **阻抗与差分家族** | `src/eprjphys/solvers/impedance.py` | `_DIFF_FAMILIES`（5 族）、`_USB_COMPONENT_RE`、`_TYPEC_COMPONENT_RE`、`_HUNDRED_OHM_COMPONENT_RE`、绿油与蚀刻常数 | **高** |
| **布局陷阱与保护器件** | `src/eprjphys/solvers/layout_pitfalls.py` | `_BAT_PROTECT_IC_RE`、`_ESD_PART_RE`、`_POWER_PROTECT_RE` 及电池/接口网络位号正则 | **高** |
| **联合阻抗电容拟合** | `src/eprjphys/solvers/joint_impedance.py` | `TDK_FITS`（厂商 MLCC MPN 精确 ESR/ESL/偏置拟合表） | **高** |
| **地回流封装寄生** | `src/eprjphys/solvers/gnd_return.py` | `_PACKAGE_RL_DEFAULTS`（6 种 SMD/钽电容封装 `(esl_nh, esr_ohm, fallback_cap_f)`）、受害网络噪声预算与介电默认值 | **中高** |
| **2.5D 热传导材料与 EPAD** | `src/eprjphys/solvers/thermal_25d.py` | `ThermalMaterialProps`（铜/FR-4 导热率、对流换热系数、发射率）、`_EPAD_PIN_NAMES`（7 个散热焊盘引脚名） | **中高** |
| **开关回路 Kelvin 采样** | `src/eprjphys/solvers/layout_switching.py` | `_SENSE_POS`（15）、`_SENSE_NEG`（15）电流采样引脚字典 | **中** |
| **原理图电气审计** | `src/eprjphys/solvers/electrical_audit.py` | `_LINT_WEIGHTS`（10 项权重）、`_DEFAULT_AUDIT_RUBRIC`（7 项评分细则） | **中** |
| **铜皮 DFM 规则** | `src/eprjphys/solvers/copper_dfm.py` | `DFM_RULE_WEIGHTS`（14 项）、`DEFAULT_DFM_*` / `DEFAULT_VIA_*` -> `ResolvedDfmRules` | **高** |
| **2D 焊盘检查规则** | `src/eprjphys/solvers/padcheck_2d.py` | `DEFAULT_PADCHECK_RULES`（13 项几何/阻焊检查阈值）、层名别名集合 | **高** |
| **分级与规则目录** | `src/eprjphys/report/rule_catalog.py` | 17 项 `RuleThresholds` 分级阈值（已有 `from_overrides()` 与 `_THRESHOLD_KEY_ALIASES`）及 8 组静态规则目录（141 条规则） | **高** |
| **EDA 适配器与 3D/修补（Tier-2）** | `adapters/jlc_schematic.py`, `adapters/jlc_eprj3.py`, `adapters/lceda_cli.py`, `solvers/collision_3d.py`, `solvers/si_line_rlgc.py`, `patching/generator.py` | `_ELECTRICAL_TYPE_MAP`（21）、`_PCB_RECORD_TYPES`（23）、`LCEDA_API_METHODS`（23）、3D 碰撞阈值、铜箔粗糙度、修补约束 | **中低** |
| **既有服务端 OTA / 信任基座** | `src/eprjphys/server/ota.py`, `src/eprjphys/server/release_trust.py`, `src/eprjphys/server/http_bridge.py` | 已有 `OtaBundleStore`（仅面向本地 JS task-module 代码热更）与纯 stdlib RFC 8032 Ed25519 验签（`ed25519_verify`/`ed25519_sign`），**无**数据知识包存储与远程拉取接口 | 基座复用 |

### 1.3 JLC EDA 前端扩展（`jlc-extension/`）

| 模块路径 | 现状与静态硬编码内容 | 优先级 |
| --- | --- | --- |
| `jlc-extension/iframe/src/js/topology_blocks.js` | `topologyType()` / `topologyRoles()` 硬编码中文 `category_zh` 正则，决定模块块类型与左/右/上/下布局位置 | **高** |
| `jlc-extension/iframe/src/js/physics_impedance.js` | `DEFAULT_LOW_SPEED_PATTERN` 低速信号过滤正则、`CHANNEL_PROFILE_OPTIONS`（22 项高速通道标准） | **高** |
| `jlc-extension/iframe/src/js/filter_esd_calc.js` | 纯客户端独立计算：`FILTER_PRESETS`（11）、`PORT_PRESETS`（8）、`ESD_CATALOG`（19 款 TVS/ESD 器件） | **高** |
| `jlc-extension/iframe/src/js/rules_config.js` | `DEFAULT_DESIGN_RULES`（35+ 项 IR/电流密度/温升/过孔/噪声/线距默认规则）与 3 套预设 | **高** |
| `jlc-extension/iframe/src/js/manifest_rules_editor.js` | `FALLBACK_LAYOUT_LIMITS`（17 项）、`GATE_GROUPS`（28）、`COMMON_WAIVER_RULE_IDS`（23）、`REGULATOR_KINDS`（4） | **高** |
| `physics_tabs.js`, `gnd_workbench.js`, `silkscreen_catalog.js`, `ws_signoff.js`, `ws_analytics.js`, `performance_guard.js`, `term_help.js` | UI 徽章文案、地回流原因文案、26 枚官方合规丝印 SVG（~159 KB）、签核/统计指标映射、大图性能阈值、术语表 | **中（Tier-2）** |

> **关键安全与沙箱结论**：JLC EDA Pro 4.x 沙箱可能禁止 `new Function()`，`build_eext.py` 亦在打包时严格禁止非白名单外部 URL。因此前端 **绝不** 直接访问远程 OTA 服务器，也不执行远程 JS 代码；统一由 Python 本地求解器负责签名校验、落盘与版本管理，再通过纯 JSON 数据包经回环 HTTP（`127.0.0.1` / `localhost`）分发至扩展并接入 `EpConfigBus` 响应式热重载。

---

## 2. Stage 2：OTA 封装架构与 10 域 Schema 契约（`schema_version = 1`）

### 2.1 分层架构与依赖边界

```mermaid
flowchart LR
    Remote["远程 HTTPS 知识包源<br/>(可选/默认关闭)"] -->|"OtaRemoteSyncClient<br/>HTTPS + 4MiB + SHA-256 + Ed25519"| Store["server/ota_catalogs.py<br/>OtaCatalogStore<br/>原子落盘 + 历史回滚"]
    LocalAPI["回环 HTTP API<br/>POST /api/v1/ota/apply|rollback|sync"] --> Store
    Store -->|"fail-closed validate + atomic swap"| Reg["core/ota_registry.py<br/>OtaCatalogRegistry<br/>(纯 stdlib · 线程安全 · ContextVar)"]
    Reg --> Core["9 个 core/ 模块<br/>(叠加/覆盖只读内置默认)"]
    Reg --> Solvers["10 个 solvers/ & report/ 模块<br/>(叠加/覆盖内置默认)"]
    Reg -->|"export_frontend_catalogs()<br/>GET /api/v1/ota/catalogs"| Ext["jlc-extension<br/>EpOtaCatalogs<br/>(纯 JSON · 零 eval · localStorage)"]
    Ext -->|"EpConfigBus.emitChange()"| UI["5 个前端业务模块<br/>(无感热更新 + 离线回退)"]
```

- **Clean Architecture 守卫**：`src/eprjphys/core/ota_registry.py` 经 AST 导入检查确认 **仅依赖 Python 3.11+ 标准库**（`__future__`, `collections.abc`, `contextlib`, `contextvars`, `copy`, `dataclasses`, `datetime`, `hashlib`, `json`, `math`, `re`, `threading`, `typing`），零导入 `adapters` / `solvers` / `server` / `http` / `urllib`。
- **并发与隔离**：`OtaCatalogRegistry` 内部使用 `threading.RLock` 实现原子 `apply()` / `rollback()` / `reset()`（保留最多 `MAX_ROLLBACK_HISTORY = 16` 个历史快照），同时支持 `ContextVar` 作用域 `ota_pack_scope(pack)`，确保单元测试与单次请求叠加互不污染。

### 2.2 10 大标准 OTA 知识域（`OTA_DOMAINS`）

| 序号 | 域名称（`domain`） | 涵盖的核心子键 | 消费层 |
| --- | --- | --- | --- |
| 1 | `power_chips` | `chips`, `integrated_inductor_modules`, `async_buck_chips`, `ldo_patterns`, `power_switch_patterns`, `isolated_voltage_codes`, `series_defaults` | `core/power_components.py` |
| 2 | `load_priors` | `category_patterns`, `current_priors_a`, `step_ratio`, `slew_multiplier` | `core/power_draft.py` |
| 3 | `topology_parts` | `functions`, `passives`, `roles`, `connector_prefixes`, `discrete_prefixes`, `frontend_block_rules` | `core/topology_parts.py`, `jlc-extension/.../topology_blocks.js` |
| 4 | `passive_models` | `mlcc_catalog`, `package_rl`, `dielectrics`, `vendor_fits`, `gnd_package_rl` | `core/passive_fields.py`, `core/component_models.py`, `solvers/joint_impedance.py`, `solvers/gnd_return.py` |
| 5 | `thermal_packages` | `templates`, `material_props`, `epad_pin_names` | `core/thermal_packages.py`, `solvers/thermal_25d.py` |
| 6 | `interfaces_and_nets` | `interface_profiles`, `rx_search`, `named_rail_voltages`, `net_patterns`, `diff_families`, `usb_component_patterns`, `typec_component_patterns`, `hundred_ohm_component_patterns`, `frontend_channel_profiles` | `core/interface_profiles.py`, `core/net_classification.py`, `solvers/impedance.py`, `jlc-extension/.../physics_impedance.js` |
| 7 | `stackup_presets` | `presets`, `aliases`, `prepreg_specs`, `prepreg_hints`, `material_constants` | `core/stackup_presets.py` |
| 8 | `protection_and_audit` | `bat_protect_ic_patterns`, `esd_part_patterns`, `power_protect_patterns`, `kelvin_sense_pos`, `kelvin_sense_neg`, `lint_weights`, `esd_catalog`, `filter_presets`, `port_presets` | `solvers/layout_pitfalls.py`, `solvers/layout_switching.py`, `solvers/electrical_audit.py`, `jlc-extension/.../filter_esd_calc.js` |
| 9 | `numeric_rules` | `layout_limits`, `rule_thresholds`, `dfm_rules`, `dfm_weights`, `padcheck_rules`, `design_rules`, `performance_budget` | `core/layout_limits.py`, `report/rule_catalog.py`, `solvers/copper_dfm.py`, `solvers/padcheck_2d.py`, `jlc-extension/.../rules_config.js`, `manifest_rules_editor.js` |
| 10 | `eda_adapters` | `electrical_type_map`, `pcb_record_types`, `lceda_api_methods`（Schema 预留） | 未来适配器热更新预留 |

### 2.3 示例 OTA JSON 知识包载荷（`schema_version = 1`）

以下完整 JSON 载荷已严格符合 `validate_ota_pack()` 校验规则，演示在软件发布后**无需重新发版**即可动态新增一款电源芯片、一种热阻封装模板、一种高速接口规范、一颗 ESD 器件及一组数值阈值：

```json
{
  "schema_version": 1,
  "pack_id": "eprjphys-kb-2026q4",
  "revision": "2026.12.16.1",
  "published_at": "2026-12-16T14:30:00Z",
  "min_engine_version": "0.4.0",
  "notes": "新增国产同步降压 IC、新型 QFN 热阻封装、PCIe6 接口、低容值 ESD 及定制规则阈值",
  "domains": {
    "power_chips": {
      "chips": {
        "NOVABUCK9900": {
          "vfb": 0.6,
          "fsw_hz": 1200000.0,
          "topology": "buck"
        }
      },
      "ldo_patterns": ["\\bNOVALDO[0-9]{3,4}\\b"]
    },
    "thermal_packages": {
      "templates": {
        "QFN-40-EP-5X5": {
          "package_family": "QFN-40-EP-5X5",
          "theta_jb": 11.5,
          "theta_jc_top": 18.0,
          "theta_ja_ref": 32.0,
          "body_size_mm": [5.0, 5.0],
          "has_exposed_pad": true,
          "epad_ratio": 0.45,
          "default_tj_max_c": 125.0,
          "aliases": ["QFN40_5X5_EP", "UQFN-40-5X5"]
        }
      }
    },
    "interfaces_and_nets": {
      "interface_profiles": [
        {
          "name": "pcie_gen6",
          "standard": "PCIe Gen6 (64 GT/s PAM4)",
          "rate_gbps": 64.0,
          "rise_ps": 12.0,
          "zdiff_ohm": 85.0,
          "pattern": "pcie[_-]?6|pcie[_-]?gen6"
        }
      ],
      "frontend_channel_profiles": [
        {
          "value": "pcie_gen6",
          "label": "PCIe Gen6 (64 GT/s PAM4)",
          "rate_gbps": 64.0,
          "rise_ps": 12.0,
          "zdiff_ohm": 85.0
        }
      ]
    },
    "protection_and_audit": {
      "esd_part_patterns": ["\\bNOVAESD05\\b"],
      "esd_catalog": [
        {
          "part": "NOVAESD05-2L",
          "vendor": "NovaSemi",
          "vrwm_v": 5.0,
          "vclamp_v": 9.5,
          "cj_pf": 0.25,
          "ipp_a": 4.5,
          "channels": 2,
          "pkg": "DFN1006-3L",
          "ports": ["usb3", "hdmi", "eth"]
        }
      ]
    },
    "numeric_rules": {
      "layout_limits": {
        "decoupling_max_distance_mm": {
          "value": 3.5,
          "enabled": true,
          "unit": "mm"
        }
      },
      "rule_thresholds": {
        "ir_drop_warn_pct": 2.5,
        "temp_error_c": 115.0
      },
      "design_rules": {
        "maxIrDropPct": 2.5,
        "maxTempC": 115.0
      }
    }
  }
}
```

---

## 3. 已接入模块矩阵（Wired Modules Matrix）

所有已接入模块均严格遵循 **“零回归默认 + 叠加/按需覆盖 + 显式用户/请求覆盖最高优先级”** 语义。

### 3.1 内核层（`src/eprjphys/core/`，9 个模块）

| 模块文件 | 消费 OTA 域 | 合并 / 覆盖语义 | 未激活或回滚时的回退行为 |
| --- | --- | --- | --- |
| `src/eprjphys/core/power_components.py` | `power_chips` | OTA `chips` / `isolated_voltage_codes` / `series_defaults` 按键覆盖内置表；`integrated_inductor_modules` / `async_buck_chips` / `ldo_patterns` / `power_switch_patterns` 追加合并 | 原封不动使用内置 `_CHIPS` 及内置正则常量 |
| `src/eprjphys/core/power_draft.py` | `load_priors` | OTA `category_patterns` 优先/追加匹配；`current_priors_a` 覆盖同名类别先验；`step_ratio` / `slew_multiplier` 覆盖默认斜率系数 | 使用内置 10 类正则与 12 档直流先验 |
| `src/eprjphys/core/topology_parts.py` | `topology_parts` | OTA `functions` 前置优先匹配；`passives` / `roles` 按键合并覆盖；`connector_prefixes` / `discrete_prefixes` 并集扩展 | 使用内置 `_FUNCTIONS` / `PASSIVES` / `ROLES` |
| `src/eprjphys/core/passive_fields.py` | `passive_models` | OTA `mlcc_catalog` 与 `package_rl` 优先查表并按键覆盖内置表 | 使用内置 `_CATALOG` / `_PACKAGE` |
| `src/eprjphys/core/component_models.py` | `passive_models` | OTA `dielectrics` 按介质名合并覆盖内置温漂/老化表 | 使用内置 `_DIELECTRICS`（5 种介质） |
| `src/eprjphys/core/thermal_packages.py` | `thermal_packages` | OTA `templates` 优先参与族名与别名匹配，可新增或覆盖内置 JEDEC 2R 封装 | 使用内置 48 种 `PACKAGE_TEMPLATES` 与 294 别名 |
| `src/eprjphys/core/interface_profiles.py` | `interfaces_and_nets` | OTA `interface_profiles` 前置优先匹配并合并进 `PROFILES`；`rx_search` 按接口名覆盖均衡预算 | 使用内置 27 套 `_DATA` 与 6 项 `_RX_SEARCH` |
| `src/eprjphys/core/net_classification.py` | `interfaces_and_nets` | OTA `named_rail_voltages` 覆盖/扩展命名轨电压；7 组 `net_patterns` 追加参与分类判定 | 使用内置 13 条编译正则与 3 条命名轨 |
| `src/eprjphys/core/stackup_presets.py` | `stackup_presets` | OTA `presets` / `aliases` / `prepreg_specs` / `prepreg_hints` / `material_constants` 叠加覆盖，支持新增自定义层叠 ID | 使用内置 108 套 `STACKUP_PRESETS` 与板材常数 |
| `src/eprjphys/core/layout_limits.py` | `numeric_rules.layout_limits` | 优先级：`显式调用方 overrides` > `ContextVar scope` > `OTA numeric_rules.layout_limits` > `DEFAULT_LAYOUT_LIMITS` | 实时代理 `LAYOUT_LIMITS` 自动回退至内置 17 项 |

### 3.2 求解器与报告层（`src/eprjphys/solvers/` & `report/`，10 个模块）

| 模块文件 | 消费 OTA 域 | 合并 / 覆盖语义 | 未激活或回滚时的回退行为 |
| --- | --- | --- | --- |
| `src/eprjphys/solvers/impedance.py` | `interfaces_and_nets` | 通过 `get_ota_compiled()` 前置 `diff_families` 并扩展 USB / Type-C / 100Ω 器件正则 | 使用内置 `_DIFF_FAMILIES` 与器件正则 |
| `src/eprjphys/solvers/layout_pitfalls.py` | `protection_and_audit` | 扩展 `_BAT_PROTECT_IC_RE` / `_ESD_PART_RE` / `_POWER_PROTECT_RE` 匹配列表 | 使用内置保护/ESD 器件正则 |
| `src/eprjphys/solvers/joint_impedance.py` | `passive_models.vendor_fits` | 扩展 `TDK_FITS`；显式传入的 `supplied` 模型仍保持最高优先级 | 使用内置 `TDK_FITS` |
| `src/eprjphys/solvers/gnd_return.py` | `passive_models.gnd_package_rl` | 前置至 `_PACKAGE_RL_DEFAULTS` 优先匹配封装寄生参数 | 使用内置 6 项 `_PACKAGE_RL_DEFAULTS` |
| `src/eprjphys/solvers/thermal_25d.py` | `thermal_packages` | `default_thermal_material_props()` 叠加 `material_props`；`_effective_epad_pin_names()` 并集扩展 `epad_pin_names` | 使用默认 `ThermalMaterialProps` 与 7 个 EPAD 引脚名 |
| `src/eprjphys/solvers/layout_switching.py` | `protection_and_audit` | `_effective_sense_pins()` 并集扩展 `kelvin_sense_pos` / `kelvin_sense_neg` | 使用内置 15+15 采样引脚集合 |
| `src/eprjphys/solvers/electrical_audit.py` | `protection_and_audit.lint_weights` | 按规则 ID 合并覆盖 `_LINT_WEIGHTS` | 使用内置 10 项 `_LINT_WEIGHTS` |
| `src/eprjphys/solvers/copper_dfm.py` | `numeric_rules` | `dfm_rules` 位于“板级/显式规则”之下、“内置默认”之上；`dfm_weights` 合并覆盖 `DFM_RULE_WEIGHTS` | 使用内置 `DEFAULT_DFM_*` 与 14 项权重 |
| `src/eprjphys/solvers/padcheck_2d.py` | `numeric_rules.padcheck_rules` | 叠加在 `DEFAULT_PADCHECK_RULES` 之上、显式 `rules` 参数之下 | 使用内置 13 项 `DEFAULT_PADCHECK_RULES` |
| `src/eprjphys/report/rule_catalog.py` | `numeric_rules.rule_thresholds` | `RuleThresholds.from_overrides()` 先叠加 OTA 阈值再叠加显式请求覆盖；`rule_catalog_as_dict()` 实时导出有效值 | 使用内置 17 项默认分级阈值 |

### 3.3 前端扩展层（`jlc-extension/iframe/src/js/`，8 个模块）

| 模块文件 | 职责与消费目录键 | 合并 / 覆盖语义 | 离线 / 失败回退 |
| --- | --- | --- | --- |
| `ota_catalog_client.js` | `EpOtaCatalogs` 客户端（规范化、schema/regex 校验、`localStorage` <=2 MB 缓存、回环守卫、去重拉取、`EpConfigBus` 广播） | 支持平铺与按域分组双结构；非回环源或 schema 错误 fail-closed | 保留内置空叠加快照或上次有效 `localStorage` 快照 |
| `config_hot_reload.js` | 注册 `'ota_catalogs'` 域并绑定共享缓存失效 | 收到 OTA 更新时按受影响域触发防抖刷新 | 不影响其余 11 个配置域 |
| `boot.js` | 引擎就绪读取 `GET /health` 的 `ota_catalog_revision` 并调用 `EpOtaCatalogs.syncIfNeeded()` | revision 未变化时跳过网络请求 | 静默捕获错误，保持内置目录 |
| `topology_blocks.js` | `topology_block_rules` | `topologyType()` 与 `topologyRoles()` 优先匹配 OTA 规则，再回退内置中文正则 | 100% 兼容原有 `category_zh` 分类与布位 |
| `physics_impedance.js` | `channel_profiles`, `net_patterns.debug_low_speed` | `getChannelProfileOptions()` 追加去重；`getActiveLowSpeedRegex()` 合并低速信号过滤正则 | 使用内置 22 项通道标准与默认低速正则 |
| `filter_esd_calc.js` | `esd_catalog`, `filter_presets`, `port_presets` | 通过实时 getter 合并内置目录；用户 `customParts` 保持最高优先级 | 使用内置 19 款 ESD / 11 滤波器 / 8 端口预设 |
| `rules_config.js` | `design_rules`（兼容 `snake_case` 与 `camelCase`） | 叠加于 `DEFAULT_DESIGN_RULES` 之上、用户 `localStorage` 覆盖之下，响应 `EpConfigBus` 重载 | 使用内置 `DEFAULT_DESIGN_RULES` |
| `manifest_rules_editor.js` | `layout_limits` | 当后端 manifest 读取未返回目录时，`getEffectiveLayoutLimitsCatalog()` 合并更新默认值并追加新规则 ID | 使用内置 `FALLBACK_LAYOUT_LIMITS`（17 项） |

---

## 4. 服务端持久化存储、预留远程同步接口与回环 HTTP API 契约

### 4.1 `OtaCatalogStore` 与预留 `OtaRemoteSyncClient`（`src/eprjphys/server/ota_catalogs.py`）

- **持久化目录**：`<ota_root>/catalogs/`（与既有的 JS task-module `OtaBundleStore` 共享 `--ota-root` / `EPRJPHYS_OTA_ROOT`，互不冲突）。
- **原子落盘与校验**：
  - 写入使用临时文件 + `flush()` + `os.fsync()` + `os.replace()` 保证崩溃一致性。
  - 每次读取、启动自动加载与回滚均重新计算 canonical JSON 的 **SHA-256** 并比对清单记录，任何磁盘篡改均 fail-closed 报错（`OTA_SHA256_MISMATCH`）。
  - 复用 `src/eprjphys/server/release_trust.py` 的纯 stdlib RFC 8032 **Ed25519** 实现提供 `sign_ota_pack()` / `verify_ota_pack_signature()`，支持默认官方公钥（`OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64`）或自定义密钥对验签。
  - 持久化维护最多 `MAX_PERSISTED_HISTORY = 16` 个历史版本以支持跨重启回滚。
- **预留远程拉取客户端（`OtaRemoteSyncClient` / `OtaRemoteSyncConfig`）**：
  - **严格 Opt-in**：默认不配置、永不自动外连；未配置环境变量 `EPRJPHYS_OTA_CATALOG_URL` 且未显式传参时返回干净的 `{"ok": False, "status": "unconfigured", "error_code": "OTA_SYNC_UNCONFIGURED"}`。
  - **强约束**：仅允许 `https://` URL（拒绝明文 `http://`、`file://` 等，返回 `OTA_SYNC_HTTPS_REQUIRED`）、单包上限 `MAX_OTA_CATALOG_BYTES = 4 MiB`、强制 SHA-256 + Ed25519 签名校验（默认 `require_signature=True`），并支持 `dry_run=True` 预检。

### 4.2 回环 HTTP API 契约（`src/eprjphys/server/http_bridge.py`）

所有 OTA 端点均受 `_check_ota_loopback()` 守卫，非回环客户端返回 `OTA_LOOPBACK_REQUIRED`。

| 端点 | 方法 | 响应 / 请求契约 | 缓存与副作用 |
| --- | --- | --- | --- |
| `/health` & `/status` | `GET` | 新增字段：`ota_catalog_enabled: true`、`ota_catalog_revision: "<revision>"`（未激活时为 `"0"`） | 只读；驱动前端 `boot.js` 按需同步 |
| `/api/v1/ota/catalogs` | `GET` | 返回 `{ok, active, revision, manifest, sha256, catalogs}`；`catalogs` 直接来自 `export_frontend_catalogs()["catalogs"]` | 只读；供 `EpOtaCatalogs.syncIfNeeded()` 拉取 |
| `/api/v1/ota/status` | `GET` | 返回 `{ok, ota_catalog_enabled, ota_catalog_revision, store_enabled, rollback_available, ..., remote_sync}` | 只读；展示存储、历史深度与远程配置公开摘要 |
| `/api/v1/ota/apply` | `POST` | 请求体 `{pack, signature?, key_id?, require_signature?}`（或直接传 pack）；校验 + 验签 + 持久化 + 原子生效；验签失败返回 HTTP 403 `OTA_SIGNATURE_INVALID`，schema 失败返回 HTTP 400 `OTA_VALIDATION_FAILED` | 成功后自动调用 `_clear_ota_affected_caches()` 清理引擎求解缓存 |
| `/api/v1/ota/rollback` | `POST` | 回滚至上一稳定快照（有 `store` 时同步更新磁盘状态），返回 `{ok, rolled_back, active, revision, manifest, sha256}` | 成功后自动清理引擎求解缓存 |
| `/api/v1/ota/sync` | `POST` | 请求体 `{url?, dry_run?}`；调用预留 `OtaRemoteSyncClient.sync()`；非 HTTPS/验签失败返回 HTTP 403 | 仅当 `status == "applied"` 时清理引擎求解缓存 |

---

## 5. 安全、信任、完整性与回滚审查清单

| 审查维度 | 实施机制 | 验证状态 |
| --- | --- | --- |
| **加密签名（Ed25519）** | 复用 `server/release_trust.py` 纯 stdlib RFC 8032 Ed25519，对 `canonical_pack_bytes()` 签验；远程同步默认强制验签，本地 `/apply` 支持显式或策略强制验签，验签失败 fail-closed 返回 403 | **PASS** |
| **内容完整性（SHA-256）** | 规范化 JSON（`sort_keys=True, separators=(",", ":")`）计算 64 位小写 hex SHA-256；写入、读取、启动恢复与回滚均实时复核 | **PASS** |
| **传输安全（HTTPS-Only）** | `OtaRemoteSyncClient` 强制 `https://` 协议与 `4 MiB` 上限，拒绝明文 HTTP 及任意非 HTTPS scheme；默认关闭不自动联网 | **PASS** |
| **本地边界（Loopback-Only）** | 后端 `_check_ota_loopback()` 与前端 `EpOtaCatalogs.isLoopbackOrigin()` 双重校验 `127.0.0.1`/`localhost`；`build_eext.py` URL 白名单确认零新增外部 URL | **PASS** |
| **零代码执行（Zero `new Function()`）** | 知识包为纯 JSON 数据结构；`ota_catalog_client.js` 与 `test_ota_extension.py` 静态断言确认零 `eval` / `new Function` / 远程脚本加载，完全兼容受限 EDA 4.x 沙箱 | **PASS** |
| **Fail-Closed 校验** | `validate_ota_pack()` 与前端 `normalizePayload()` 均强制校验 `schema_version == 1`、拒绝未知域、检查有限数值范围（拒绝 `NaN`/`Inf`/越界）、预编译并限制正则长度（`<= 2048` 字符） | **PASS** |
| **原子持久化与回滚** | 磁盘写入采用 `temp + fsync + os.replace`，内存切换采用 `RLock` 原子快照替换 + 16 层回滚栈，应用/回滚联动清空引擎求解缓存，异常时保持上一有效状态不变 | **PASS** |

---

## 6. 延后 / Tier-2 候选清单（已预留 Schema，待后续迭代接入）

以下模块在 Stage 1 已完成盘点，并在 `OTA_DOMAINS` 中预留对应域或扩展槽位，Stage 2 为控制变更面暂不改动其运行时逻辑：

1. **EDA 适配器映射（`eda_adapters` 域已预留）**：
   - `src/eprjphys/adapters/jlc_schematic.py`（`_ELECTRICAL_TYPE_MAP` 21 项）
   - `src/eprjphys/adapters/jlc_eprj3.py`（`_PCB_RECORD_TYPES` 23 项、`_COPPER_LAYER_TYPES`）
   - `src/eprjphys/adapters/lceda_cli.py`（`LCEDA_API_METHODS` 23 项）
2. **核心低频启发式与参数**：
   - `src/eprjphys/core/device_fields.py`（25 项 BOM 表头中英文别名）
   - `src/eprjphys/core/intent.py`（`_REGULATOR_KIND_ALIASES`、`DEFAULT_MAX_IR_DROP_MV`）
   - `src/eprjphys/core/pinout.py`（`_DIFF_SUFFIX_PAIRS` 8 组差分后缀对）
   - `src/eprjphys/core/performance_mode.py` 与 `jlc-extension/.../performance_guard.js`（大图性能阈值，`numeric_rules.performance_budget` 已预留并导出至前端）
3. **求解器与修补细分常数**：
   - `src/eprjphys/solvers/collision_3d.py`（3D 干涉容差）、`solvers/si_line_rlgc.py`（铜箔粗糙度）、`solvers/via_check.py`（孔壁折减）、`patching/generator.py`（21 项 `PatchConstraints`）
4. **前端展示文案与大型静态资源**：
   - `physics_tabs.js` / `gnd_workbench.js`（徽章与原因文案）、`ws_signoff.js` / `ws_analytics.js`（指标映射表）、`term_help.js`（术语词典）、`silkscreen_catalog.js`（26 枚官方合规丝印 SVG，体量 ~159 KB，建议独立分包按需增量更新）
5. **CLI 运维子命令**：
   - `src/eprjphys/cli/main.py` 后续可增加 `eprjphys ota status / apply / rollback / sync` 子命令封装 `OtaCatalogStore` 与 `OtaRemoteSyncClient`。

---

## 7. 验证与测试结果汇总

所有 Stage 2 代码修改完成后，执行了全量自动化测试、静态代码检查、架构依赖审计与前端打包一致性校验，结果全部通过：

| 检查项 | 执行命令 / 范围 | 结果 |
| --- | --- | --- |
| **OTA 专项测试套件** | `uv run pytest tests/test_ota_core.py tests/test_ota_server_solvers.py tests/test_ota_scheduler.py tests/test_ota_extension.py -v` | **31/31 PASSED**（`test_ota_core`: 11、`test_ota_server_solvers`: 12、`test_ota_scheduler`: 6、`test_ota_extension`: 2，耗时 7.58s） |
| **相关既有回归测试** | `uv run pytest tests/test_ota_and_precheck.py tests/test_build_iframe.py tests/test_release_signing_and_trust.py` | **47/47 PASSED**（合计 **78/78 PASSED**） |
| **Ruff 静态代码检查** | `uv run ruff check` 覆盖全部新增/修改的 OTA Python 文件（含 `ota_scheduler.py`、`scripts/ota_publish.py`、`tests/test_ota_scheduler.py` 等） | **All checks passed!**（0 errors） |
| **前端单文件打包校验** | `uv run python jlc-extension/build_iframe.py --check` | **PASS**（`iframe/index.html is up to date (77 partials)`） |
| **Clean Architecture 审计** | AST 扫描 `src/eprjphys/core/ota_registry.py` 全部 import | **PASS**（100% Python stdlib，零跨层依赖） |
| **跨层契约与 URL 白名单** | 核对 `http_bridge.py` (`/health`, `/api/v1/ota/catalogs`, `/api/v1/ota/status`) <-> `ota_registry.py` <-> `ota_catalog_client.js` <-> `boot.js`；对照 `build_eext.py` 检查 `iframe/index.html` URL 白名单 | **PASS**（字段完全一致，零违规外部 URL，零 `eval`/`new Function`） |

---

## 8. 生产 OTA 静态托管发布与空闲感知自动更新调度（Stage 3）

### 8.1 静态托管 OTA 仓库架构（CNCF TUF + Netlify / GitHub Pages / GitHub Releases）

生产分发采用**零自定义服务端、纯静态只读托管**架构，依托成熟开源标准 **CNCF Graduated `The Update Framework (TUF)`（`python-tuf` v7+）+ 官方 RFC 8032 Ed25519 双重签名**，直接复用项目既有静态站与 GitHub 生态（不依赖额外自建云主机）：

- **既有 Netlify 静态托管集成（`netlify.toml`）**：
  - 仓库既有 `netlify.toml` 已配置 VitePress 文档站（`base = "docs/guide"`、`publish = ".vitepress/dist"`）；发布至 `docs/guide/public/ota/v1/` 的签名静态树将由 Netlify CDN 自动提供 HTTPS/TLS 1.3 与 `ETag` / `If-None-Match`（`304 Not Modified`）。
  - `netlify.toml` 已配置显式 `[[headers]]` 缓存与安全头：
    - `/ota/v1/manifest.json` 与 `/ota/v1/tuf/*`：`Cache-Control: no-cache`、`X-Content-Type-Options: nosniff`
    - `/ota/v1/packs/*` 与 `/ota/v1/bundles/*`：`Cache-Control: public, max-age=31536000, immutable`、`X-Content-Type-Options: nosniff`
- **多目标静态发布工具（`scripts/ota_publish.py`）**：
  - 通过 `uv run --with tuf --with cryptography python scripts/ota_publish.py ...` 按需运行，不向 `pyproject.toml` 引入额外运行期依赖；零硬编码服务器地址/密钥，本地 TUF 与 Ed25519 私钥严格保存在 gitignored `.local/ota-keys/`。
  - **Netlify / VitePress / GitHub Pages 模式**：`--out-dir docs/guide/public/ota/v1`（或 `.local/ota-stage/v1`）生成签名 `manifest.json`、`packs/<sha256>.json`、CNCF TUF v1.0.31 元数据 `tuf/{root,1.root,targets,snapshot,timestamp}.json` 以及通用 `_headers` 文件。
  - **GitHub Releases 模式**：`--github-release <tag> [--github-repo owner/repo]` 自动启用 `--flat-urls` 适配扁平资产 URL，并在本地安装 `gh` CLI 时执行 `gh release upload --clobber`。
  - **发布后验真**：`--verify-url <https://.../manifest.json>` 自动执行 `ETag` / `If-None-Match`（`304`）与 `OtaRemoteSyncClient.sync(dry_run=True)`（`require_https=True, require_signature=True`）端到端校验。
- **验证状态**：本地静态树预演（`.local/ota-stage/v1/`）已验证官方 Ed25519 签名、单调递增 TUF 元数据与 `_headers` 生成；此前临时验证的阿里云测试路由已完整回滚并清理，线上零残留。

### 8.2 引擎端与扩展端空闲感知自动更新调度器

为避免在启动瞬间、求解计算高峰或宿主卡顿时抢占 CPU / 阻塞主线程，两端均内嵌了**空闲感知（Idle-Aware）定时检查器**：

| 维度 | Python 引擎端（`src/eprjphys/server/ota_scheduler.py`） | JLC 扩展端（`jlc-extension/iframe/src/js/ota_catalog_client.js`） |
| --- | --- | --- |
| **启动宽限期** | 默认 `180s`（`EPRJPHYS_OTA_STARTUP_DELAY_S`），启动阶段绝不触发拉取 | 默认 `90s`（`DEFAULT_STARTUP_GRACE_MS`），打开 iframe 阶段绝不抢占初始化 |
| **检查周期与触发** | 默认 `21600s`（6h，`EPRJPHYS_OTA_CHECK_INTERVAL_S`）+ 10% 抖动；仅在配置 `EPRJPHYS_OTA_CATALOG_URL`（或显式启用 `EPRJPHYS_OTA_AUTO_UPDATE`）时运行 | 默认 `30 min`（`DEFAULT_CHECK_INTERVAL_MS`）定时巡检 + 接收 `/health` 与心跳 `ota_catalog_revision` 通知排队（同样等待空闲窗口） |
| **宿主负载与卡顿探针** | `HostLoadProbe`（纯 stdlib 跨平台采样：Windows `GetSystemTimes` / Linux `/proc/stat` / POSIX `getloadavg`）：CPU > `45%`（`EPRJPHYS_OTA_MAX_HOST_CPU_PCT`）、`ota_busy_count() > 0` 或求解后 `30s` 冷却期内（`EPRJPHYS_OTA_SOLVE_COOLDOWN_S`）自动延迟 | 被动监听键鼠/滚轮交互（需空闲 `>= 10s`）；检测引擎/UI 忙碌（`activeBusyTasks`、`PerformanceGuard.isBusy()`、`EngineController.phase`）；主线程事件循环延迟探针（滞后 `> 50ms` 判定 `MAIN_THREAD_JANK`） |
| **退避与零带宽预检** | 延迟原因记录于 `last_deferred_reason` 并指数退避（`60s` -> `1800s`）；空闲窗口内先发 `If-None-Match` / `ETag` 条件请求，命中 `304` 或 revision/sha256 未变时跳过整包下载 | 延迟后指数退避（`15s` -> `5 min`）；空闲窗口内按节流周期轻推 `POST /api/v1/ota/sync` 并拉取回环 `GET /api/v1/ota/catalogs`，生效后经 `EpConfigBus` 广播 |
| **可观测性与生命周期** | `BridgeServer` 托管守护线程启停，`GET /api/v1/ota/status` 暴露 `auto_update` 状态块；更新生效自动调用 `clear_ota_affected_caches()` | `boot.js` 注册 `startScheduler()` 与 `pagehide` `stopScheduler()`；暴露 `EpOtaCatalogs.getSchedulerState()` 供诊断 |
