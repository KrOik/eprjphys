# 同封装去耦换料

先用 `eprjphys_power_pdntarget` 或 `eprjphys_power_zprofile` 查超标频带。确认供电网、地网、负载端、电源等效阻抗、工作电压、温度和阻抗掩模。只比较已布线的两焊盘同封装位置，包括预留且已接通的 DNP。核对真实 MPN、额定电压、直流偏压和温度降额、ESR 与 ESL。

对随包 STM32 板，用 `eprjphys_power_viastudy` 或 `eprjphys_signal_loopstudy` 比较六个位号。把 `<board_ref>` 换成 `board_sanity` 返回值。以下为草稿条件，按工程需要在 `config` 同级传 `intent_path`。

```json
{
  "board_ref":"<board_ref>",
  "config":{"net":"3V3","dx_mm":0.5,"joint_synthesis":{
    "budget":{"M":1},
    "candidates":{"mlcc":[
      {"refdes":"C16","mpn":"C1005X5R1V155K050BC"},
      {"refdes":"C18","mpn":"C1005X5R1V155K050BC"},
      {"refdes":"C19","mpn":"C1005X5R1V155K050BC"},
      {"refdes":"C20","mpn":"C1005X5R1V155K050BC"},
      {"refdes":"C21","mpn":"C1005X5R1V155K050BC"},
      {"refdes":"C22","mpn":"C1005X5R1V155K050BC"}
    ]},
    "pdn":{"band_hz":[100000,30000000]},
    "weights":{"dc":0,"pdn":1,"antiresonance":0},
    "include_singleton_summary":true
  }}
}
```

读 `singleton_summaries` 或紧凑结果的 `singleton_highlights`，按原排名汇报峰值、频率、局部反谐振峰及其迁移。此例只优化频带峰值，掩模未给出，不能声称已达标。单一候选可用 `eprjphys_remedy_whatif` 的 `candidate_patches` 传 `{"kind":"fit_mlcc","refdes":"C16","mpn":"C1005X5R1V155K050BC"}`，读 `pdn_preview`。

此例草稿中 C22 排第一，C19 排第二，C16 排第三。C22 的 `mounting_package_only` 表明供电扇出超出提取范围，地侧也受限。安装电感贡献按零计入，实际值未知。保留排名并报告 C16 的 `coupled_copper` 对照值约 1.753 nH。使用随包意图文件后 C19 排第一。同电流对照仍可换榜，应检查原有电容模型的来源。以当次证据为准。

直接预演和联合试算的 DC 离散模型不同，传给 PDN 的等效铜阻也可能不同。只在各自同一套基线下计算收益。内置特性图拟合、未核实寄生和有限搜索均需注明。缺封装、连通或额定值依据时仅报告阻断原因。最终由工程师核对焊盘、原理图、采购和实测。
