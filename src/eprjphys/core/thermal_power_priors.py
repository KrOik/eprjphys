"""Unconfirmed thermal operating scenarios. Never import current limits or PI stress loads."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass

from .net_classification import is_ground_like_net
from .passive_fields import resistance
from .power_components import signed_voltage_from_net_name
from .thermal_packages import _extract_body_dims_mm


@dataclass(frozen=True)
class PowerEstimate:
    typical_w: float
    basis: str
    rail_draws: tuple[tuple[str, float], ...] = ()
    source: str = "assumed_scenario"
    confidence: str = "low"
    family: str = ""


# Datasheet-verified package dissipation priors for multi-rail / on-chip-SWR / specialized silicon.
# Tuple: (regex, typical_total_w, rail_draws_dict[(v_min, v_max) -> amps], label)
_SILICON_PACKAGE_POWER_PRIORS: tuple[
    tuple[re.Pattern[str], float, tuple[tuple[float, float, float], ...], str], ...
] = (
    (
        re.compile(r"RTL8370[NS]?", re.I),
        2.10,
        ((0.85, 1.25, 0.85), (2.9, 3.6, 0.38)),
        "Realtek RTL8370N 8-port GbE switch (1.0V core + 3.3V PHY active)",
    ),
    (
        re.compile(r"RTL8367[NS]?", re.I),
        1.45,
        ((0.9, 1.25, 0.71), (2.9, 3.6, 0.22)),
        "Realtek RTL8367N/S 5-port GbE switch (1.05V core + 3.3V PHY active)",
    ),
    (
        re.compile(r"RTL8156B?G?", re.I),
        1.25,
        ((0.8, 1.05, 0.175), (2.9, 3.6, 0.165)),
        "Realtek RTL8156BG 2.5GbE USB3 controller (0.9V core + 3.3V PHY)",
    ),
    (
        re.compile(r"RTL8153B?", re.I),
        0.80,
        ((2.9, 3.6, 0.24),),
        "Realtek RTL8153B GbE USB3 controller (active link)",
    ),
    (
        re.compile(r"USB7206C?", re.I),
        1.45,
        ((1.0, 1.3, 0.85), (2.9, 3.6, 0.15)),
        "Microchip USB7206C 6-port USB3.2 Gen2 hub (1.15V core + 3.3V IO)",
    ),
    (
        re.compile(r"GL3523", re.I),
        0.90,
        ((4.4, 5.6, 0.18), (2.9, 3.6, 0.12)),
        "Genesys GL3523 USB3.1 Gen1 hub (active 4-port)",
    ),
    (
        re.compile(r"VL81[23]", re.I),
        0.80,
        ((4.4, 5.6, 0.16), (2.9, 3.6, 0.10)),
        "VIA Labs VL812/813 USB3.0 4-port hub (internal 1.2V SWR + 3.3V LDO)",
    ),
    (
        re.compile(r"CH634[A-Z]?", re.I),
        0.60,
        ((4.4, 5.6, 0.12), (2.9, 3.6, 0.18)),
        "WCH CH634X USB3.2 hub (internal 1.2V buck + 3.3V LDO, ~179 mA)",
    ),
    (
        re.compile(r"VL160", re.I),
        0.12,
        ((2.9, 3.6, 0.036),),
        "VIA Labs VL160 USB-C 10Gbps mux",
    ),
    (
        re.compile(r"ISOUSB211", re.I),
        0.78,
        ((4.4, 5.6, 0.156), (2.9, 3.6, 0.12)),
        "TI ISOUSB211DPR high-speed isolated USB2 repeater (HS active ~156 mA)",
    ),
    (
        re.compile(r"USB2514B?", re.I),
        0.35,
        ((2.9, 3.6, 0.106),),
        "Microchip USB2514B 4-port USB2.0 hub (active ~106 mA @ 3.3V)",
    ),
    (
        re.compile(r"CH334[HPF]?", re.I),
        0.28,
        ((2.9, 3.6, 0.085), (4.4, 5.6, 0.056)),
        "WCH CH334 USB2.0 4-port hub (~85 mA @ 3.3V)",
    ),
    (
        re.compile(r"CH318T", re.I),
        0.24,
        ((2.9, 3.6, 0.072),),
        "WCH CH318T isolated USB2.0 repeater (~72 mA @ 3.3V)",
    ),
    (
        re.compile(r"CH347[FT]?", re.I),
        0.13,
        ((2.9, 3.6, 0.039),),
        "WCH CH347F high-speed USB2 bridge (~39 mA @ 3.3V)",
    ),
    (
        re.compile(r"CH34[01][A-Z0-9]*", re.I),
        0.065,
        ((2.9, 5.5, 0.015),),
        "WCH CH340/CH341 USB-UART/I2C bridge (~15 mA active)",
    ),
    (
        re.compile(r"AD9959", re.I),
        0.68,
        ((1.65, 1.95, 0.34), (2.9, 3.6, 0.02)),
        "ADI AD9959 500MSPS 4-ch DDS (1.8V 340mA + 3.3V 20mA)",
    ),
    (
        re.compile(r"RP2040", re.I),
        0.14,
        ((2.9, 3.6, 0.042),),
        "Raspberry Pi RP2040 dual-core MCU (active ~42 mA @ 3.3V)",
    ),
    (
        re.compile(r"HPM5E\d+", re.I),
        0.45,
        ((1.05, 1.35, 0.25), (2.9, 3.6, 0.045)),
        "HPMicro HPM5E00 EtherCAT MCU (1.2V core + 3.3V IO/PHY)",
    ),
    (
        re.compile(r"STM32G431", re.I),
        0.10,
        ((2.9, 3.6, 0.030),),
        "ST STM32G431 170MHz FOC MCU (active ~30 mA @ 3.3V)",
    ),
    (
        re.compile(r"STM32F405", re.I),
        0.20,
        ((2.9, 3.6, 0.060),),
        "ST STM32F405 168MHz MCU (active ~60 mA @ 3.3V)",
    ),
    (
        re.compile(r"ESP32[-_]?C3", re.I),
        0.28,
        ((2.9, 3.6, 0.085),),
        "Espressif ESP32-C3 Wi-Fi/BLE MCU (active ~85 mA @ 3.3V)",
    ),
    (
        re.compile(r"YT8512|CH390|DP83848|LAN8720", re.I),
        0.25,
        ((2.9, 3.6, 0.075),),
        "10/100M Ethernet PHY transceiver (~75 mA @ 3.3V)",
    ),
    (
        re.compile(r"MAX5980", re.I),
        0.16,
        ((36.0, 58.0, 0.0033),),
        "ADI MAX5980 quad PoE+ PSE controller (48V * 3.3 mA)",
    ),
    (
        re.compile(r"TPS2372", re.I),
        0.15,
        ((36.0, 58.0, 0.003),),
        "TI TPS2372 PoE++ PD interface controller",
    ),
    (
        re.compile(r"LM506[09]", re.I),
        0.031,
        ((10.0, 60.0, 0.0013),),
        "TI LM5069 hot-swap gate controller (24V * 1.3 mA Iq)",
    ),
    (
        re.compile(r"INA226", re.I),
        0.0011,
        ((2.7, 5.5, 0.00033),),
        "TI INA226 current/power monitor (3.3V * 330 uA Iq)",
    ),
    (
        re.compile(r"MP2980", re.I),
        0.25,
        ((4.5, 36.0, 0.020),),
        "MPS MP2980 4-switch buck-boost controller (Iq + 4x MOSFET gate drive)",
    ),
    (
        re.compile(r"TPS211[67]", re.I),
        0.002,
        (),
        "TI TPS2117 power mux (Rds_on=60 mOhm, Iq=1.35 uA)",
    ),
    (
        re.compile(r"XPD9\d\d|CH224[AKQ]?|CH211C?|HUSB238", re.I),
        0.04,
        ((3.0, 5.5, 0.008),),
        "USB-PD sink/protocol controller IC (~40 mW)",
    ),
    (
        re.compile(r"LTC4412", re.I),
        0.0002,
        (),
        "ADI LTC4412 ideal-diode controller (Iq=11 uA)",
    ),
    # Batch-2 verified silicon package priors:
    (
        re.compile(r"FT2232\w*|FT4232\w*", re.I),
        0.231,
        ((2.9, 3.6, 0.070),),
        "FTDI FT2232HL high-speed USB2 dual bridge (70 mA @ 3.3V)",
    ),
    (
        re.compile(r"FE2\.1", re.I),
        0.45,
        ((4.4, 5.6, 0.090), (2.9, 3.6, 0.090)),
        "Terminus FE2.1 7-port USB2.0 hub (active HS ~90-155 mA)",
    ),
    (
        re.compile(r"SL2\.1A", re.I),
        0.35,
        ((4.4, 5.6, 0.070),),
        "SL2.1A 4-port USB2.0 hub (~70 mA @ 5V)",
    ),
    (
        re.compile(r"RTL8305\w*", re.I),
        0.62,
        ((2.9, 3.6, 0.188),),
        "Realtek RTL8305NB 5-port 10/100M Ethernet switch (~0.62 W active)",
    ),
    (
        re.compile(r"JL1111\w*", re.I),
        0.20,
        ((2.9, 3.6, 0.060),),
        "JLSemi JL1111 10/100M Ethernet PHY (~60 mA @ 3.3V)",
    ),
    (
        re.compile(r"AK4490\w*", re.I),
        0.215,
        ((4.5, 5.6, 0.033), (2.9, 3.6, 0.015)),
        "AKM AK4490 32-bit stereo DAC (VDDLR 33 mA @ 5V + DVDD 14 mA @ 3.3V)",
    ),
    (
        re.compile(r"AK4118\w*", re.I),
        0.083,
        ((2.9, 3.6, 0.025),),
        "AKM AK4118 192kHz S/PDIF audio receiver (~25 mA @ 3.3V)",
    ),
    (
        re.compile(r"AN3034|QCC30\d\d", re.I),
        0.083,
        ((2.9, 3.6, 0.025),),
        "Qualcomm QCC3034 Bluetooth audio module (~25 mA @ 3.3V)",
    ),
    (
        re.compile(r"PCM2706\w*", re.I),
        0.105,
        ((2.9, 3.6, 0.032), (4.4, 5.6, 0.024)),
        "TI PCM2706C USB stereo audio DAC (32 mA @ 3.3V)",
    ),
    (
        re.compile(r"ES9023\w*", re.I),
        0.083,
        ((2.9, 3.6, 0.025),),
        "ESS ES9023 24-bit audio DAC (~25 mA @ 3.3V)",
    ),
    (
        re.compile(r"PGA2310\w*", re.I),
        0.30,
        ((11.0, 16.0, 0.010),),
        "TI PGA2310 / +/-15V stereo audio volume stage (~0.30 W)",
    ),
    (
        re.compile(r"ADS8329\w*", re.I),
        0.026,
        ((4.5, 5.6, 0.0052), (2.9, 3.6, 0.0052)),
        "TI ADS8329 16-bit 1-MSPS SAR ADC (5.2 mA @ 5V)",
    ),
    (
        re.compile(r"DAC8562\w*", re.I),
        0.006,
        ((4.5, 5.6, 0.0012),),
        "TI DAC8562 dual 16-bit DAC (1.2 mA @ 5V)",
    ),
    (
        re.compile(r"AD8317\w*", re.I),
        0.0726,
        ((2.9, 3.6, 0.022), (4.5, 5.6, 0.022)),
        "ADI AD8317 1MHz-10GHz RF log detector (22 mA @ 3.3V)",
    ),
    (
        re.compile(r"IP236[689]\w*", re.I),
        0.45,
        (),
        "Injoinic IP2368 100W 4-switch PD buck-boost controller (logic + 4x gate drive)",
    ),
    (
        re.compile(r"IP5306\w*", re.I),
        0.12,
        (),
        "Injoinic IP5306 5V power-bank boost/charger PMIC (active standby/boost loss)",
    ),
    (
        re.compile(r"EC190708\w*", re.I),
        0.0001,
        (),
        "EC190708 CMOS 1-key power latch controller (Iq ~5 uA)",
    ),
    (
        re.compile(r"STC8H\w*", re.I),
        0.035,
        ((2.9, 3.6, 0.0106), (4.5, 5.6, 0.007)),
        "STC8H 8051 MCU active (~10.5 mA @ 3.3V)",
    ),
    (
        re.compile(r"SP3485\w*|MAX3485\w*", re.I),
        0.075,
        ((2.9, 3.6, 0.023),),
        "RS-485 transceiver active 120-ohm bus driver (~23 mA @ 3.3V)",
    ),
    (
        re.compile(r"SP3232\w*|MAX3232\w*", re.I),
        0.055,
        ((2.9, 3.6, 0.017),),
        "RS-232 charge-pump transceiver active (~17 mA @ 3.3V)",
    ),
    (
        re.compile(r"LM74800\w*", re.I),
        0.015,
        (),
        "TI LM74800 ideal-diode controller (Iq=0.6 mA charge pump)",
    ),
    (
        re.compile(r"LM74700\w*", re.I),
        0.002,
        (),
        "TI LM74700 reverse-battery ideal-diode controller (Iq=80 uA)",
    ),
    (
        re.compile(r"DRV8701\w*", re.I),
        0.12,
        (),
        "TI DRV8701 H-bridge smart gate driver (charge pump + 4x gate drive)",
    ),
    (
        re.compile(r"EG213[123]\w*", re.I),
        0.06,
        ((10.0, 18.0, 0.005),),
        "EG Micro EG2131/2133 half-bridge gate driver (Vcc*Iq + gate charge)",
    ),
    (
        re.compile(r"MP1907\w*", re.I),
        0.06,
        ((10.0, 15.0, 0.005),),
        "MPS MP1907 half-bridge gate driver (12V*Iq + gate charge)",
    ),
    (
        re.compile(r"TMC2209\w*", re.I),
        0.40,
        ((10.0, 26.0, 0.033),),
        "Trinamic TMC2209 stepper driver (2-phase Rds_on=170 mOhm @ 0.8A RMS)",
    ),
    (
        re.compile(r"CH32V307\w*", re.I),
        0.132,
        ((2.9, 3.6, 0.040),),
        "WCH CH32V307 144MHz RISC-V MCU (~40 mA @ 3.3V)",
    ),
    (
        re.compile(r"AT32F403\w*|AT32F41[35]\w*", re.I),
        0.12,
        ((2.9, 3.6, 0.036),),
        "Artery AT32F403/415 MCU (~36 mA @ 3.3V)",
    ),
    (
        re.compile(r"STM32G071\w*", re.I),
        0.045,
        ((2.9, 3.6, 0.014),),
        "ST STM32G071 64MHz ESC MCU (~14 mA @ 3.3V)",
    ),
    (
        re.compile(r"STM32G030\w*", re.I),
        0.050,
        ((2.9, 3.6, 0.015),),
        "ST STM32G030 MCU + multiplexed display drive (~15 mA @ 3.3V)",
    ),
    (
        re.compile(r"R7FA2E\d\w*", re.I),
        0.026,
        ((2.9, 3.6, 0.008),),
        "Renesas RA2E1 48MHz Cortex-M23 MCU (~8 mA @ 3.3V)",
    ),
    (
        re.compile(r"SGM3157\w*", re.I),
        0.0001,
        (),
        "SG Micro SGM3157 CMOS SPDT analog switch (Iq=1 uA)",
    ),
    (
        re.compile(r"VL53L0\w*", re.I),
        0.033,
        ((2.9, 3.6, 0.010),),
        "ST VL53L0X optical ToF distance sensor (active ranging ~10 mA @ 3.3V)",
    ),
)
# Bipolar-capable op-amp / precision amplifier quiescent currents (A) across (V_pos - V_neg).
_BIPOLAR_OPAMP_IQ_A: tuple[tuple[re.Pattern[str], float, str], ...] = (
    (
        re.compile(r"TPA6120\w*", re.I),
        0.035,
        "TI TPA6120A2 Class-AB headphone amp (Iq=27 mA + nominal load)",
    ),
    (
        re.compile(r"OPA1612\w*", re.I),
        0.0072,
        "TI OPA1612 dual audio op-amp (Iq=7.2 mA across V+ to V-)",
    ),
    (
        re.compile(r"OPA2277\w*", re.I),
        0.0016,
        "TI OPA2277 dual precision op-amp (Iq=1.6 mA across V+ to V-)",
    ),
    (re.compile(r"NE5532\w*", re.I), 0.0065, "TI NE5532 dual low-noise audio op-amp (Iq=6.5 mA)"),
    (re.compile(r"OPA693", re.I), 0.013, "TI OPA693 wideband buffer (Iq=13 mA across V+ to V-)"),
    (
        re.compile(r"ADA4857", re.I),
        0.005,
        "ADI ADA4857 high-speed op-amp (Iq=5 mA across V+ to V-)",
    ),
    (re.compile(r"LMV358\w*", re.I), 0.0004, "LMV358 low-power dual op-amp (Iq=0.4 mA)"),
    (re.compile(r"LMV321\w*", re.I), 0.00015, "LMV321 low-power single op-amp (Iq=150 uA)"),
    (re.compile(r"LM358|LM2904", re.I), 0.001, "LM358 dual op-amp (Iq=1 mA)"),
    (re.compile(r"MCP602[124]", re.I), 0.004, "Microchip MCP6024 quad op-amp (Iq=4 mA)"),
)


# Series values are representative *operating scenarios*, not manufacturer limits.
# The calibrated package table above always takes precedence over these broad families.
def _rules(rows):
    return tuple(
        (re.compile(r"(?<![A-Z0-9])(?:" + pattern + ")", re.I), value, label)
        for pattern, value, label in rows
    )


_SOC = "应用处理器"
_FPGA = "FPGA"
_DRAM = "动态存储器"
_FIXED_W = _rules(
    (
        (r"RK3588", 4.0, _SOC),
        (r"RK3576|BCM271[12]", 3.0, _SOC),
        (r"RK356[68]|H61[68]|H6(?![A-Z0-9])|A133|T507|A523", 2.0, _SOC),
        (r"RK3399|M?IMX8", 2.5, _SOC),
        (r"RK3562|RK332[68]|RV1126|(?:MC)?IMX[67]", 1.3, _SOC),
        (r"RV110[69]", 1.0, _SOC),
        (r"T113|V85\d", 0.8, _SOC),
        (r"V3S|R128|F1C[12]00", 0.55, _SOC),
        (r"SG200[02]|CV18[01]\d", 0.9, _SOC),
        (r"XCZU\d+", 4.0, _FPGA),
        (r"XC7Z0?(?:35|45|100)|XC7K(?:325|410|160)", 3.0, _FPGA),
        (r"XC7Z0(?:07|10|14|15|20)", 1.4, _FPGA),
        (r"XC7A(?:100|200)", 1.5, _FPGA),
        (r"XC7A(?:15|25|35|50|75)", 0.85, _FPGA),
        (r"XC6SLX|XC7S", 0.55, _FPGA),
        (r"GW2A[\w-]*?(?:18|55)|GW5A", 0.80, _FPGA),
        (r"GW1N", 0.22, _FPGA),
        (r"EP4CE|10CL", 0.60, _FPGA),
        (r"5CE", 1.0, _FPGA),
        (r"LFE5U|ECP5", 0.70, _FPGA),
        (r"ICE40|LCMXO2", 0.12, _FPGA),
        (r"LPDDR[45]|MT53|K4U|CXDB|H9H|RS(?:1G|512M)32", 0.30, _DRAM),
        (r"DDR[34]|MT41|K4[AB]|NT5CC|W63", 0.28, _DRAM),
        (r"SDRAM|W9825", 0.12, _DRAM),
        (r"EMMC|KLM|FEMDNN|THGBM", 0.18, "嵌入式闪存"),
        (r"W25Q|GD25Q|MX25L|AT24C", 0.015, "串行存储器"),
        (r"ESP32[-_]?(?:C[236]|S2|H2)|ESP8266", 0.25, "无线 MCU"),
        (r"ESP32(?:[-_ ]?(?:S3|P4|D0|WROOM|WROVER|MINI|PICO)|$|\s)", 0.35, "无线 MCU"),
        (r"AP62\d\d|RTL88\d\d|BL6[01]\d|RTL872\d|BK72\d\d", 0.28, "无线模组"),
        (r"NRF5[1234]|CH5[789]\d|CC2[56]\d\d|STM32W[BL]|SX12[67]\d|LLCC68", 0.065, "低功耗无线"),
        (r"RTL837[23]", 2.6, "以太网交换机"),
        (r"RTL8211|YT85[23]1|KSZ9031|W5500|W5100", 0.50, "千兆 PHY / 以太网控制器"),
        (r"RTL8125|YT8821", 1.2, "2.5G 以太网"),
        (r"CS4398|PCM179\d|ES90[13]8|AK449[37]", 0.20, "音频 DAC"),
        (r"ES83(?:11|88)|WM89[678]\d|TLV320|CS4344|PCM5102|MS8416", 0.075, "音频编解码器"),
        (r"TPA311[068]|TPA325\d", 0.75, "功放自身损耗"),
        (r"HT6872|NS4150|PAM840\d|MAX98357|LM4871", 0.18, "小功率功放自身损耗"),
        (r"TJA10[45]\d|SN65HVD23\d|SIT1042|MCP25[156]\d", 0.15, "CAN 接口"),
        (r"ADM2[45]8\d|ISO1050|ISO308\d|CA-?IS30[589]\d", 0.30, "隔离总线"),
        (r"ADUM1[24]\d\d|ISO77\d\d|CA-?IS37\d\d", 0.045, "数字隔离器"),
        (r"MPU6(?:[05]00|050)|ICM[-_]?[24]\d+|BMI[012]\d\d", 0.012, "惯性传感器"),
        (
            r"FD6288|FD210\d|IR21(?:0[134]|10|36)|EG21(?:04|3[123])|DRV830[123]|DRV832\d|"
            r"UCC272\d\d|LM510\d",
            0.12,
            "栅极驱动自身损耗 Vcc×Iq + 栅极充放电损耗",
        ),
        (r"MP653\d|DRV88\d\d|DRV8313|TB6612|A4988|L298", 0.35, "集成电机驱动自身损耗"),
    )
)

# mA per package. Use the primary supply once, even when VDDA is fed via a bead.
_CURRENT_MA = _rules(
    (
        (r"STM32[FH]7|GD32H7|GD32F4[57]0|AT32F43[57]|HPM[56]|MIMXRT1\d+", 105, "高主频 MCU"),
        (
            r"STM32(?:[FG]4|F3|L4[PRQS]|U5)|GD32F[34]|AT32F4(?:03|13|15|21|23|25)|"
            r"CH32V(?:20[38]|30[357])|RP2040|RP2350|APM32F4|HC32F4|N32G4|TMS320F28|MK[26]\d",
            33,
            "中高性能 MCU",
        ),
        (r"STM32F10[12357]|GD32F1|GD32E103|CH32[FV]103|APM32[FE]1|LPC1[137]", 29, "主流 MCU"),
        (
            r"STM32(?:[FCG]0|L4[1-7])|GD32E(?:23\d|50\d)|CH32X035|CW32|MM32|APM32F0|"
            r"N32G0|HC32[FL]1|R7FA[246]|ATSAMD",
            17,
            "入门 MCU",
        ),
        (
            r"STM32L[01]|MSP430|STC(?:8|12|15|89)|AT89|ATMEGA|ATTINY|PIC1[268]|CH32V00\d|"
            r"PY32F0|STM8|N76E|MS51",
            10,
            "低功耗 / 8 位 MCU",
        ),
        (r"MT6816|AS504[78]|AS5600|TLE5012", 15, "磁编码器"),
    )
)

_AMPLIFIER_MA = _rules(
    (
        (r"INA163", 10, "仪表放大器"),
        (r"OPA333", 0.2, "精密运放"),
        (r"RS6334", 3.2, "四路运放"),
        (r"GS8552|SGM8552", 1.5, "双路运放"),
        (r"TLV9062", 1.1, "双路运放"),
        (r"AD8605|OP07", 1.3, "精密运放"),
        (r"TL072|TL082", 2.8, "双路运放"),
        (r"INA240", 1.8, "电流检测放大器"),
        (r"INA180|INA199|TP181", 0.25, "电流检测放大器"),
    )
)

_BACKUP = re.compile(r"(?:^|[/_])(?:VBAT|VRTC|VBACKUP|VCC_RTC|VDD_RTC)(?:$|[_\d])", re.I)
_SIGNAL = re.compile(
    r"(?:^|[_/])(?:EN|RSTN?|RESET|SCL|SDA|VREF|VSEL|PGOOD|DET|PWM|CTL|ADC)\d*(?:$|_)", re.I
)
_CORE = re.compile(r"^VDD_(?:CPU|GPU|NPU|LOG|VDENC|DDR)|^VCCINT", re.I)
_PMIC = re.compile(r"^RK80[568]", re.I)
_EXCLUDED = re.compile(
    r"屏蔽|插座|排针|连接器|机械|显示屏|散热|SHIELD|CLIP|SOCKET|HEADER|CONN|OLED|LCD|"
    r"FPC|FFC|^74\w*1G|^(?:REF\d|TL431|LM404|TX[BS]01|TS5A|CD405|ADG\d|SN74)",
    re.I,
)


def is_backup_rail(net: str) -> bool:
    return bool(_BACKUP.search(net))


def _main_rail(rails, target=3.3):
    """Prefer a digital/main supply over a reference, analog branch or USB sense."""
    return min(
        rails,
        key=lambda n: (
            bool(re.search(r"AVDD|AVCC|VDDA|VCCA|3V3A|VBUS", n, re.I)),
            abs(rails[n] - target),
            n,
        ),
        default=None,
    )


def _current(positive, negative, amps, label, *, bipolar=False, catalog=False, target=3.3):
    pn = max(positive, key=positive.get) if bipolar and positive else _main_rail(positive, target)
    if pn is None:
        return None
    nn = min(negative, key=negative.get) if bipolar and negative else None
    delta = positive[pn] - negative.get(nn, 0)
    span = f"{pn}={positive[pn]:g} V"
    if nn:
        span = f"({span} − {nn}={negative[nn]:g} V)"
    elif bipolar:
        span = f"({span} − 0 V)"
    key = "Iq" if bipolar else "I_typ"
    return PowerEstimate(
        delta * amps,
        f"{label} · {span} × {key}={amps * 1000:.4g} mA",
        tuple((n, amps) for n in (pn, nn) if n),
        "datasheet_catalog" if catalog else "assumed_scenario",
        "medium" if catalog else "low",
    )


def _package(watts, label, positive, draws=()):
    """Allocate one package budget across domains without duplicating it on each rail."""
    currents = {}
    if draws:
        for low, high, amps in draws:
            nets = {n: v for n, v in positive.items() if low <= v <= high}
            if nets:
                currents[_main_rail(nets)] = amps
        # Several calibrated packages list alternative supplies (e.g. USB hub).
        total = sum(positive[n] * a for n, a in currents.items())
        if total > watts * 1.05:
            currents = {n: a * watts / total for n, a in currents.items()}
    elif label in {_SOC, _FPGA, _DRAM}:
        # Approximate dynamic power shares. Never multiply the entire package by rail count.
        weights = {}
        for n, v in positive.items():
            if re.search(r"_MEM_|_VSEL|_P$|_FB$", n, re.I):
                continue
            if re.search(r"VDD_(?:CPU_BIG|NPU)", n, re.I):
                weights[n] = 9
            elif _CORE.search(n):
                weights[n] = 1.5
            elif v <= 1.25:
                weights[n] = 0.2
            elif v <= 3.6:
                weights[n] = 0.1
        if label == _SOC and not any(v <= 1.25 for v in positive.values()):
            # I/O-only evidence cannot allocate a missing CPU domain to an I/O LDO.
            weights.clear()
        total = sum(weights.values())
        currents = {n: watts * weight / total / positive[n] for n, weight in weights.items()}
    elif label == "音频 DAC" and len(positive) >= 2:
        # Split the package budget between the analog and digital supplies.
        analog = max(positive, key=positive.get)
        digital = min(positive, key=positive.get)
        if positive[analog] > positive[digital]:
            currents = {
                analog: 0.8 * watts / positive[analog],
                digital: 0.2 * watts / positive[digital],
            }
        else:
            currents[_main_rail(positive)] = watts / positive[analog]
    elif positive:
        pn = _main_rail(positive, 5 if label == "CAN 接口" else 3.3)
        currents[pn] = watts / positive[pn]
    basis = f"{label} · 典型活跃工况 P≈{watts:g} W（待确认）"
    if currents:
        basis += "，供电分摊 " + "、".join(
            f"{n}={positive[n]:g} V×{a * 1000:.3g} mA" for n, a in sorted(currents.items())
        )
    return PowerEstimate(watts, basis, tuple(currents.items()), family=label)


def estimate_load(entry, nets, volts, pad_count):
    """Match calibrated part, family, catalog current, then guarded package fallback."""
    role = entry["role"]
    if not entry["is_heat_candidate"] or role not in {"mcu", "ic", "motor_driver", "load_switch"}:
        return None
    value = entry["value"] or ""
    footprint = entry["footprint"] or ""
    meta = f"{value} {entry.get('part_family') or ''}".strip()
    positive = {
        n: volts[n]
        for n in sorted(nets)
        if volts.get(n, 0) > 0 and not is_backup_rail(n) and not _SIGNAL.search(n)
    }
    negative = {n: volts[n] for n in sorted(nets) if volts.get(n, 0) < 0}
    for pattern, watts, draws, label in _SILICON_PACKAGE_POWER_PRIORS:
        if pattern.search(meta):
            return _package(watts, label, positive, draws)
    if role == "load_switch":
        return None
    for pattern, amps, label in _BIPOLAR_OPAMP_IQ_A:
        if pattern.search(meta):
            exact = entry["status"]["identity_status"] == "exact_mpn_verified"
            return _current(
                positive, negative, amps, f"静态耗散 · {label}", bipolar=True, catalog=exact
            )
    for pattern, ma, label in _AMPLIFIER_MA:
        if pattern.search(meta):
            return _current(positive, negative, ma / 1000, f"{value} {label}", bipolar=True)
    spec = entry.get("_spec")
    # Retain the catalog operating point for a single known PHY supply.
    if (
        spec
        and spec.category == "eth_phy"
        and len(positive) == 1
        and 2.9 <= next(iter(positive.values())) <= 3.6
        and spec.params.get("i_typ_a")
    ):
        return _current(
            positive,
            {},
            spec.params["i_typ_a"],
            f"目录典型电流 · {spec.canonical_name}",
            catalog=bool(spec.datasheet_ref),
        )
    for pattern, watts, label in _FIXED_W:
        if pattern.search(meta):
            return _package(watts, label, positive)
    if role == "motor_driver":
        return None
    if re.search(r"(?<![A-Z])FBGA[-_]?(?:200|315)(?!\d)", footprint, re.I):
        return _package(0.30, _DRAM, positive)
    for pattern, ma, label in _CURRENT_MA:
        if pattern.search(meta):
            supplies = {n: v for n, v in positive.items() if 1.5 <= v <= 5.5}
            if not supplies:
                return PowerEstimate(ma * 0.0033, f"{label} · 假设主供电 3.3 V × {ma:g} mA")
            return _current(supplies, {}, ma / 1000, f"{value} {label}")

    if _EXCLUDED.search(f"{meta} {footprint}") or _EXCLUDED.search(entry.get("_extra_meta", "")):
        return None
    bga = re.search(r"(?:BGA|FCCSP|FFG)[-_]?(\d+)?", footprint, re.I)
    if bga and re.match(r"^(?:U|IC)", entry["ref"], re.I):
        width, height = _extract_body_dims_mm(footprint) or (0, 0)
        balls = int(bga.group(1) or pad_count)
        if (width * height >= 225 or max(balls, pad_count) >= 256) and (
            any(v <= 1.25 for v in positive.values())
            or sum(n.upper().startswith("VDD_") for n in nets) >= 2
        ):
            est = _package(2.2, _SOC, positive)
            return PowerEstimate(2.2, f"大尺寸 BGA + 核心轨参考 · {est.basis}", est.rail_draws)

    if spec:
        if spec.category in {
            "ldo",
            "power_regulator",
            "load_switch",
            "charger_pmic",
            "diode_mosfet",
        }:
            return None
        amps = spec.params.get("i_typ_a") or spec.params.get("iq_operating_a")
        if isinstance(amps, (float, int)) and math.isfinite(amps) and amps > 0:
            vr = spec.params.get("vin_range_v")
            analog = spec.category == "opamp_vref"
            if isinstance(vr, (tuple, list)) and len(vr) == 2 and not (analog and negative):
                positive = {n: v for n, v in positive.items() if min(vr) <= v <= max(vr)}
            return _current(
                positive,
                negative,
                amps,
                f"目录典型电流 · {spec.canonical_name}",
                bipolar=analog,
                catalog=bool(spec.datasheet_ref),
            )
    if pad_count < 8:
        return None
    supplies = {n: v for n, v in positive.items() if 0.6 <= v <= 5.5}
    ma = 8 if pad_count <= 16 else 20 if pad_count <= 48 else 35
    return _current(supplies, {}, ma / 1000, f"通用有源芯片参考估算（{pad_count} 脚）")


@dataclass(frozen=True)
class Stage:
    input_net: str | None
    outputs: tuple[str, ...]
    iq_a: float
    efficiency: float | None = None  # None denotes a linear regulator.
    note: str = ""


def _ldo_stage(entry, nets, volts, typed):
    value = entry["value"].upper()
    iq = entry.get("iq_a") or (0.005 if re.search(r"1117|78M|LM317", value) else 0.00005)
    note = ""
    if typed:
        vin, out = typed.input_net, typed.output_net
        iq = typed.quiescent_current_a or iq
    else:
        negative = bool(re.search(r"^(?:MC|LM|L|UA)?79|^LM337", value))
        rails = sorted(
            (n for n in nets if volts.get(n, 0) * (-1 if negative else 1) > 0),
            key=lambda n: abs(volts[n]),
        )
        if len(rails) == 2:
            out, vin = rails
        elif len(rails) == 1:
            vin = rails[0]
            unnamed = [
                n
                for n in nets
                if n not in volts and re.match(r"^(?:V(?:CC|DD|OUT|A)|AVDD|VDDA|[AD]VCC)", n, re.I)
            ]
            if len(unnamed) != 1:
                return None
            out = unnamed[0]
            fixed = re.search(r"^(?:XC62\d\d[A-Z]?|ME62\d\d[A-Z]?|TPS763)(\d\d)", value)
            if fixed:
                volts[out] = int(fixed.group(1)) / 10
                note = "型号固定输出"
            elif "LM317" in value and volts[vin] >= 7:
                volts[out] = 5.0
                note = "可调输出未定，假设 5 V"
            else:
                return None
        else:
            return None
    if not volts.get(vin) or not volts.get(out) or volts[vin] * volts[out] <= 0:
        return None
    if abs(volts[vin]) < abs(volts[out]):
        return None
    if abs(volts[vin]) == abs(volts[out]):
        if "TPS763" not in value:
            return None
        # Nominal 5 V LDO on USB 5 V. Regulation is not guaranteed near dropout.
        volts[out] = volts[vin] - 0.1
        note = "压差不足，假设跟随输入并压降 0.1 V"
    return Stage(vin, (out,), iq, note=note)


def _switch_stage(entry, nets, volts, typed, coils, diodes, resistors):
    value = entry["value"].upper()
    pmic = bool(_PMIC.match(value))
    boost = bool(re.search(r"MT3608|SX1308|BOOST", value))
    eta = 0.85 if boost or "LM2596" in value else 0.90
    iq = 0.001
    note = ""
    if pmic:
        iq = 0.04
        eta = 0.92
    elif value.startswith("RK860"):
        # High conversion ratio (system bus to sub-volt core) at partial load.
        eta = 0.80
        note = "低压核心轨部分负载"
    elif value.startswith("MP8759"):
        eta = 0.94
    if typed and not pmic:
        if typed.confirmed and 0 < typed.efficiency_pct < 100:
            eta = typed.efficiency_pct / 100
        return Stage(
            typed.input_net, (typed.output_net,), typed.quiescent_current_a or iq, eta, note
        )
    rails = {n for n in nets if volts.get(n, 0) > 0 and not _SIGNAL.search(n)}
    outputs = set()
    for sw in sorted(nets & coils.keys()):
        if volts.get(sw) or _CORE.search(sw):
            continue  # a supply shared with an unrelated inductor is not a switching node
        for other in coils[sw]:
            if boost:
                for out in diodes.get(sw, ()):
                    if not volts.get(out):
                        # An anonymous boost output can be resolved through its FB divider.
                        for fb in nets & resistors.keys():
                            top, bottom = resistors[fb].get(out), resistors[fb].get(None)
                            if top and bottom and 1 < top / bottom < 45:
                                volts[out] = 0.6 * (1 + top / bottom)
                                note = "假设反馈 0.6 V × (1 + R上/R下)"
                    if volts.get(out, 0) > volts.get(other, 0):
                        outputs.add(out)
            elif volts.get(other, 0) > 0:
                outputs.add(other)
    if pmic:
        outputs.update(
            n
            for n in rails
            if re.match(r"^V(?:DD|CC)", n, re.I)
            and volts[n] <= 3.6
            and not re.search(r"NLDO|PLDO_S", n, re.I)
        )
    if not outputs and len(rails) == 2:
        outputs.add((max if boost else min)(rails, key=volts.get))
    if not outputs or (not pmic and len(outputs) != 1):
        return None
    vin = max(sorted(rails - outputs), key=volts.get, default=None)
    if not vin:
        vin = next((n for n in sorted(nets) if n.upper() in {"DCBUS", "VIN", "VBUS"}), None)
    if vin in outputs:
        return None
    return Stage(vin, tuple(sorted(outputs)), iq, eta, note)


def _stage_losses(stages, volts, rail_catalog_load_a):
    """Walk from loads to sources once. Reject cyclic or ambiguous back-feeds."""
    owners = defaultdict(list)
    for ref, stage in stages.items():
        for out in stage.outputs:
            owners[out].append(ref)
    pending = dict(stages)
    estimates = {}
    while pending:
        inputs = {stage.input_net for stage in pending.values()}
        ready = [ref for ref, stage in pending.items() if not inputs.intersection(stage.outputs)]
        if not ready:
            break
        for ref in ready:
            stage = pending.pop(ref)
            vin = abs(volts.get(stage.input_net, 0))
            amps = {n: rail_catalog_load_a[n] / len(owners[n]) for n in stage.outputs}
            pout = sum(abs(volts[n]) * a for n, a in amps.items())
            pq = vin * stage.iq_a
            if stage.efficiency is None:
                out = stage.outputs[0]
                vout = abs(volts[out])
                loss = (vin - vout) * amps[out] + pq
                basis = (
                    f"({vin:g} − {vout:g}) V × {amps[out] * 1000:.4g} mA"
                    f" + {vin:g} V × {stage.iq_a * 1000:g} mA"
                )
            else:
                if not pout and not pq:
                    continue
                loss = pout * (1 / stage.efficiency - 1) + pq
                basis = f"ΣPout={pout:.4g} W × (1/{stage.efficiency:g} − 1) + Pq={pq:.4g} W"
                if not vin:
                    basis += "（输入电压未知，未计静态损耗）"
            if loss <= 0 or not math.isfinite(loss):
                continue
            outputs = "、".join(n for n in stage.outputs if amps[n]) or "、".join(stage.outputs)
            note = "，并联均分" if any(len(owners[n]) > 1 for n in amps) else ""
            basis = (
                f"{stage.input_net or '输入'} → {outputs}{note} · 下游典型负载推算自身损耗 {basis}"
            )
            if stage.note:
                basis += f"（{stage.note}）"
            draws = ()
            if vin:
                supply_a = (pout + loss) / vin
                rail_catalog_load_a[stage.input_net] += supply_a
                draws = ((stage.input_net, supply_a),)
            estimates[ref] = PowerEstimate(loss, basis, draws, source="power_tree_derived")
    return estimates


def _join_supply_branches(nets, by_ref, volts):
    """Collapse same-voltage jumpers and beads for load accounting only."""
    parents = {}

    def root(n):
        while n in parents:
            n = parents[n]
        return n

    for ref, ns in nets.items():
        if len(ns) != 2:
            continue
        entry = by_ref[ref]
        value = entry["value"]
        if not (
            (entry["role"] == "resistor" and resistance(value) == 0)
            or (
                entry["role"] == "inductor"
                and (ref.upper().startswith("FB") or re.match(r"BLM|UPZ|MPZ|CBM", value, re.I))
            )
        ):
            continue
        a, b = sorted((root(n) for n in ns), key=lambda n: (n.startswith("$"), len(n), n))
        if a == b or a not in volts or b not in volts or abs(volts[a] - volts[b]) > 0.01:
            continue
        parents[b] = a
    return {n: root(n) for n in parents}


def estimate_board_power(board, by_ref, intent):
    """Use draft topology and voltages only. Rebuild all currents from thermal scenarios."""
    pads = defaultdict(list)
    for pad in board.pads:
        if pad.refdes in by_ref:
            pads[pad.refdes].append(pad.net)
    all_nets = set(board.nets) | {p.net for p in board.pads if p.net}
    volts = {n: v for n in all_nets if (v := signed_voltage_from_net_name(n, all_nets))}
    typed = {}
    if intent:
        for rail in intent.rails:
            if rail.nominal_voltage_v:
                volts[rail.net] = rail.nominal_voltage_v
        for reg in intent.regulators:
            if reg.input_net and reg.kind in {"ldo", "switcher", "isolated"}:
                typed[reg.refdes] = reg
                volts[reg.output_net] = reg.voltage_v
    nets = {
        ref: {n for n in pads[ref] if n and (n in volts or not is_ground_like_net(n))}
        for ref in by_ref
    }
    for n in all_nets:
        if _CORE.search(n):
            volts.setdefault(n, 0.9)
    coils, diodes, resistors = defaultdict(set), defaultdict(set), defaultdict(dict)
    for ref, entry in by_ref.items():
        ns = nets[ref]
        role = entry["role"]
        if role == "resistor" and len(pads[ref]) == 2 and len(ns) in (1, 2):
            ohms = resistance(entry["value"])
            if ohms and ohms > 0:
                for n in ns:
                    other = next(iter(ns - {n}), None)
                    if other or any(p and is_ground_like_net(p) for p in pads[ref]):
                        resistors[n][other] = ohms
        if len(ns) != 2:
            continue
        if role == "inductor" and not re.match(r"^(?:FB|BLM|UPZ|MPZ)", entry["value"], re.I):
            links = coils
        elif role in {"power_diode", "signal_diode"}:
            links = diodes
        else:
            continue
        a, b = ns
        links[a].add(b)
        links[b].add(a)

    stages = {}
    for ref, entry in by_ref.items():
        reg = typed.get(ref)
        if entry["role"] == "ldo":
            stage = _ldo_stage(entry, nets[ref], volts, reg if reg and reg.kind == "ldo" else None)
        elif (
            entry["role"] == "dcdc" or _PMIC.match(entry["value"]) and entry["role"] == "regulator"
        ):
            stage = _switch_stage(entry, nets[ref], volts, reg, coils, diodes, resistors)
        else:
            continue
        if stage:
            stages[ref] = stage

    branches = _join_supply_branches(nets, by_ref, volts)
    for ref, stage in list(stages.items()):
        vin = branches.get(stage.input_net, stage.input_net)
        outputs = tuple(sorted({branches.get(n, n) for n in stage.outputs}))
        if vin in outputs:
            del stages[ref]
        else:
            stages[ref] = Stage(vin, outputs, stage.iq_a, stage.efficiency, stage.note)

    estimates = {}
    for ref, entry in by_ref.items():
        est = estimate_load(entry, nets[ref], volts, len(pads[ref]))
        if est and math.isfinite(est.typical_w) and est.typical_w > 0:
            estimates[ref] = est

    # Processor-active scenario with optional peripheral I/O at light duty.
    # Keep calibrated part-specific values intact. Scale only family scenarios.
    families = {e.family for e in estimates.values()}
    compute = {_SOC, _DRAM} <= families
    rail_catalog_load_a = defaultdict(float)
    for ref, est in estimates.items():
        if compute and est.family in {
            "千兆 PHY / 以太网控制器",
            "2.5G 以太网",
            "音频编解码器",
            "小功率功放自身损耗",
            "无线模组",
            "嵌入式闪存",
        }:
            est = PowerEstimate(
                est.typical_w * 0.10,
                f"处理器活跃，外设轻载 P≈{est.typical_w:g} W×10% · 活跃参考 {est.basis}",
                tuple((n, a * 0.10) for n, a in est.rail_draws),
                family=est.family,
            )
            estimates[ref] = est
        for net, amps in est.rail_draws:
            rail_catalog_load_a[branches.get(net, net)] += amps
    estimates.update(_stage_losses(stages, volts, rail_catalog_load_a))
    return estimates
