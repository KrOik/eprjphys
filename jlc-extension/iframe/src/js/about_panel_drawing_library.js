  // ===== About Workbench: Structured Panel Cutout Libraries (Calibrated on 100 Real JLC Boards) =====
  const AboutPanelDrawingLibrary = (() => {
    const EXCLUDED_PACKAGE_RE = /^(?:SOP|SOIC|SO-\d|ESOP|SSOP|TSSOP|MSOP|VSSOP|WSON|DFN|QFN|VQFN|TQFN|UQFN|SQFN|LQFN|UFQFPN|WQFN|HVQFN|LFCSP|QFP|LQFP|TQFP|BGA|FBGA|TFBGA|LGA|PLCC|WLCSP|SOT-\d|TSOT|SC-70|TO-220|TO-247|TO-252|TO-263|TO-92|DIP-\d+_L|SMD-\d+_L|CAP-TH|CAP-SMD|IND-SMD|IND-TH|OSC-SMD|OSC-TH|CRYSTAL|HC-49|XFMR|RELAY-|BAT-TH|BAT-SMD|ANT-SMD|FUSE-|F0402|F0603|F0805|F1206|F1812|F2410|\d+\*\d+\*\d+)/i;
    const EXCLUDED_TOKEN_RE = /FIDUCIAL|NET[-_]?TIE|跳线焊盘|SOLDER[-_]?JUMPER|TOGO_MODE|18650|CR1220|CR2032|HFD4|散热片/i;
    const EXCLUDED_REF_RE = /^(?:FID|MARK|NT|SJ)\d*$/i;

    const LED_CUTOUT_LIBRARY = [
      { id: 'led-tht-5mm', test: /5MM|BD5\.0|D5\.0/i, shape: 'circle', d: 5.2, w: 5.2, h: 5.2, heightMm: 8.5, desc: '5mm 直插指示灯' },
      { id: 'led-tht-3mm', test: /3MM|BD3\.0|D3\.0|LED-TH/i, shape: 'circle', d: 3.2, w: 3.2, h: 3.2, heightMm: 5.5, desc: '3mm 直插指示灯' },
      { id: 'led-rgb-0404', test: /0404/i, shape: 'circle', d: 1.8, w: 1.6, h: 1.6, heightMm: 0.6, desc: '微型 RGB 指示灯 (0404)' },
      { id: 'led-rgb-1515', test: /1515|1615|0606|L1\.6[-_]W1\.5|L1\.5[-_]W1\.5/i, shape: 'circle', d: 2.2, w: 2.0, h: 1.9, heightMm: 0.8, desc: '多脚 RGB 指示灯 (1515/1615)' },
      { id: 'led-rgb-2020', test: /2020|L2\.0[-_]W2\.0/i, shape: 'circle', d: 2.6, w: 2.4, h: 2.4, heightMm: 1.0, desc: 'RGB 指示灯 (2020)' },
      { id: 'led-smd-3528', test: /3528|2835|L3\.5[-_]W2\.8/i, shape: 'rect', d: 3.6, w: 3.7, h: 3.0, heightMm: 1.5, desc: 'RGB/贴片指示灯 (3528)' },
      { id: 'led-rgb-3535', test: /3535|L3\.5[-_]W3\.5/i, shape: 'rect', d: 3.7, w: 3.7, h: 3.7, heightMm: 1.5, desc: 'RGB 彩灯 (3535)' },
      { id: 'led-rgb-5050', test: /5050|L5\.0[-_]W5\.0|WS2812|SK6812|APA102/i, shape: 'rect', d: 5.2, w: 5.2, h: 5.2, heightMm: 1.6, desc: 'RGB 彩灯 (5050)' },
      { id: 'led-side-emit', test: /99-218|SIDE[-_]?LED/i, shape: 'slot', d: 3.6, w: 3.6, h: 1.8, heightMm: 1.4, desc: '侧发光指示灯' },
      { id: 'led-smd-0402', test: /0402|(?:^|[-_])L1\.0(?:\b|[-_])/i, shape: 'circle', d: 1.8, w: 1.8, h: 1.4, heightMm: 0.6, desc: '状态指示灯 (0402)' },
      { id: 'led-smd-0603', test: /0603|(?:^|[-_])L1\.6(?:\b|[-_])/i, shape: 'circle', d: 2.2, w: 2.2, h: 1.8, heightMm: 0.8, desc: '状态指示灯 (0603)' },
      { id: 'led-smd-0805', test: /0805|(?:^|[-_])L2\.0(?:\b|[-_])/i, shape: 'circle', d: 2.4, w: 2.4, h: 1.8, heightMm: 0.9, desc: '状态指示灯 (0805)' },
      { id: 'led-smd-1206', test: /1206|(?:^|[-_])L3\.2(?:\b|[-_])/i, shape: 'circle', d: 3.0, w: 3.2, h: 2.0, heightMm: 1.1, desc: '状态指示灯 (1206)' },
    ];

    const CONNECTOR_CUTOUT_LIBRARY = [
      { id: 'dc-barrel', family: 'power', test: /DC[-_]?IN|DC[-_]?0\d{2}|DC-02IB|BARREL/i, defaultSideEntry: true, heightMm: 10.5, desc: 'DC 电源插座 (母座)' },
      { id: 'av-rca', family: 'av', test: /AV-\d|AV3-|AV同芯|莲花座|\bRCA\b/i, defaultSideEntry: true, heightMm: 10.5, desc: 'RCA/AV 同芯插座' },
      { id: 'optical-audio', family: 'audio_optical', test: /PLT133|TOSLINK|SPDIF/i, defaultSideEntry: true, heightMm: 10.0, desc: '光纤音频接口' },
      { id: 'hdmi-dp', family: 'video', test: /HDMI|DISPLAYPORT/i, defaultSideEntry: true, heightMm: 6.2, desc: 'HDMI/DP 视频接口' },
      { id: 'audio-jack', family: 'audio', test: /AUDIO-SMD|AUDIO-TH|PJ-3\d+|PJ3\d+/i, defaultSideEntry: true, heightMm: 5.0, desc: '音频接口 (母座)' },
      { id: 'usb-type-c', family: 'usb', test: /TYPE[-_]?C|USB[-_]?C/i, defaultSideEntry: true, heightMm: 3.26, desc: 'Type-C 母座' },
      { id: 'usb-a', family: 'usb', test: /USB[-_]?3\.0[-_]?A|USB[-_]?A[-_]|USB[-_]?M-|AM180|AF90|AF180|U-G-04WS|U221|U231|U264|XUBF|GT-USB-2020|10\.0-QTJ6\.3|USB-301WD/i, defaultSideEntry: true, heightMm: 7.0, desc: 'USB-A 母座' },
      { id: 'usb-micro-mini', family: 'usb', test: /MICRO[-_]?USB|MINI[-_]?USB|USB[-_]?B[-_]/i, defaultSideEntry: true, heightMm: 3.2, desc: 'Micro/Mini-USB 母座' },
      { id: 'rj45-sfp', family: 'network', test: /RJ45|8P8C|HR91\d+|LPJ\d+|RJP-\d+|RJ-064|RCH56|HANRUN|MAGJACK|SFP/i, defaultSideEntry: true, heightMm: 13.5, desc: 'RJ45 网络接口' },
      { id: 'rf-coax', family: 'rf', test: /SMA-SMD|SMA-TH|SMA-KE|BWSMA|BNC|IPEX|BWIPX|U\.FL|MMCX/i, defaultSideEntry: true, heightMm: 6.5, desc: '射频同轴接口' },
      { id: 'card-slot', family: 'card', test: /TF-SMD|TF-PUSH|MICRO[-_]?SD|SD[-_]?CARD|SIM-SMD|SIMCARD|SMN-\d+/i, defaultSideEntry: true, heightMm: 1.9, exemptFromHeightFilter: true, desc: 'TF/SD/SIM 卡槽' },
      { id: 'power-xt-mr', family: 'power', test: /XT30|XT60|XT90|MR30/i, defaultSideEntry: true, heightMm: 10.5, desc: 'XT/MR 电源接口' },
      { id: 'terminal-block', family: 'terminal', test: /KF301|KF128|KF2EDG|KF260|KF7\.62|XY118|WJ500|WJ15EDG|HT396|VH3\.96|B\d+P-VH|BH\d+P-VH|2EDG|DB2ERC|DG301|MKDS|PHOENIX|2060-453|接线端子|CONN-TH_(?:\d+P-)?P(?:5\.0[08]?|3\.96|3\.81|3\.50|7\.62)/i, defaultSideEntry: true, heightMm: 10.5, desc: '接线端子' },
      { id: 'wafer-jst', family: 'wafer', test: /XH2\.?54|XH-\d+A|(?:^|[-_])PH2\.?0|B\d+B-PH|GH1\.?25|GH125|SH1\.?0|ZH1\.?5|MX1\.?25|KF2510|WAFER|MOLEX|JST|53261-|53047-|A1002|A1257|A1251|A2001|A2541|HX250\d+|2501S-\d+P|X1251WRS|HDGC\d*|1\.0K-BH|1\.25T-\d+|SM0\dB|BM0\dB/i, defaultSideEntry: false, heightMm: 6.0, desc: '线对板插座' },
      { id: 'fpc-b2b', family: 'fpc', test: /FPC[-_]|FFC|EC200M|CARRIERPADS|\bB2B[-_]|BTB[-_]|MEZZ/i, defaultSideEntry: false, heightMm: 2.2, desc: 'FPC/板对板接口' },
      { id: 'idc-box-header', family: 'idc', test: /IDC[-_]|DC3[-_]|BOX[-_]?HDR|牛角|简牛/i, defaultSideEntry: false, heightMm: 8.8, desc: 'IDC 牛角座' },
      { id: 'pin-header-socket', family: 'header', test: /HDR[-_]|HDR2\.54|HDR2\.0|HDR1\.27|HEADER|PIN[-_]?HDR|PINSOCKET|SWD|JTAG|J_2\.54|排针|排母|CONN-TH_|CONN-SMD_/i, defaultSideEntry: false, heightMm: 8.5, desc: '排针/排母接口' },
    ];

    const BUTTON_CUTOUT_LIBRARY = [
      { id: 'btn-cap-7x7', test: /SW-TH_6P-L7\.0-W7\.0|L7\.0-W7\.0/i, shape: 'rect', w: 7.0, h: 7.0, d: 7.0, heightMm: 6.5, isSideEntryPort: false, desc: '自锁/方形帽按键 (7x7)' },
      { id: 'btn-cap-5p8', test: /5\.8ZSPT/i, shape: 'rect', w: 5.8, h: 5.8, d: 5.8, heightMm: 6.5, isSideEntryPort: false, desc: '自锁/方形帽按键 (5.8x5.8)' },
      { id: 'btn-side-tht', test: /K2-1102BQ|TC-1102N|ST-0-102/i, shape: 'rect', useCompDims: true, heightMm: 4.0, isSideEntryPort: true, desc: '侧按轻触开关' },
      { id: 'btn-side-smd', test: /TS24CA|ST-1133|YTSB|W2\.5-LS9|L4\.7-W3\.5.*-EH|SIDE|卧贴|侧按/i, shape: 'rect', useBodyDims: true, heightMm: 2.6, isSideEntryPort: true, desc: '侧按轻触开关' },
      { id: 'btn-tact-3x4', test: /3X4X?2?|L3\.9-W(?:2\.9|3\.0)|L4\.0-W2\.9|TS-1088/i, shape: 'circle', d: 2.0, heightMm: 2.0, isSideEntryPort: false, desc: '微型轻触按键 (3x4)' },
      { id: 'btn-tact-4p2x3p2', test: /L4\.2-W3\.[234]/i, shape: 'circle', d: 2.2, heightMm: 2.5, isSideEntryPort: false, desc: '贴片轻触按键 (4.2x3.2)' },
      { id: 'btn-tact-6x3p5', test: /L6\.[02]-W3\.[36]|3\.6X6\.1|L3\.5-W6\.1|YZA-021/i, shape: 'circle', d: 2.2, heightMm: 2.5, isSideEntryPort: false, desc: '贴片轻触按键 (6x3.5)' },
      { id: 'btn-tact-4p5', test: /L4\.5-W4\.5|PTS647/i, shape: 'circle', d: 2.8, heightMm: 2.5, isSideEntryPort: false, desc: '贴片轻触按键 (4.5x4.5)' },
      { id: 'btn-tact-5p2', test: /L5\.2-W5\.2/i, shape: 'circle', d: 3.2, heightMm: 3.0, isSideEntryPort: false, desc: '贴片轻触按键 (5.2x5.2)' },
      { id: 'btn-tact-6x6', test: /L6\.[06]-W6\.[05]|6X6|B3F-10/i, shape: 'circle', d: 3.6, heightMm: 4.0, isSideEntryPort: false, desc: '轻触按键 (6x6)' },
    ];

    const SWITCH_CUTOUT_LIBRARY = [
      { id: 'sw-thumbwheel-side', test: /SIQ-02/i, shape: 'rect', isSideEntryPort: true, heightMm: 4.5, desc: '波轮/三向拨动开关' },
      { id: 'sw-nav-5way', test: /SKRHABE|SKRH/i, shape: 'rect', w: 7.6, h: 7.6, isSideEntryPort: false, heightMm: 4.5, desc: '五向导航开关' },
      { id: 'sw-rocker-mr5', test: /MR5-111|ROCKER|船型/i, shape: 'rect', isSideEntryPort: false, heightMm: 8.0, desc: '船型/电源开关' },
      { id: 'sw-side-slide', test: /SS-?12|SK-?12|SK-?22|UK-H\d+|MK-12|MST22|TM-2023|BDKG-3P-H2MM|K1-1502SA|PCM12|MSK[-_]?\d+/i, shape: 'rect', isSideEntryPort: true, heightMm: 4.2, desc: '侧拨滑动开关' },
      { id: 'sw-dip', test: /DSHP\d+|DSWB\d+|DIP[-_]?SW|KH-BM2\.54|拨码/i, shape: 'rect', isSideEntryPort: false, heightMm: 3.0, desc: 'DIP 拨码开关' },
      { id: 'sw-top-slide-toggle', test: /UK-G0701|SM_MED-06S|HANDSWITCH|TOGGLE|SLIDE|拨动/i, shape: 'slot', isSideEntryPort: false, heightMm: 4.2, desc: '直插拨动/钮子开关' },
    ];

    const POT_ENCODER_LIBRARY = [
      { id: 'enc-ec11-side', test: /EC11B/i, shape: 'rect', d: 7.4, useCompDims: true, isSideEntryPort: true, heightMm: 15.0, desc: 'EC11 卧式旋转编码器' },
      { id: 'enc-ec11-vert', test: /EC11|EC12|ROTARY[-_]?ENC/i, shape: 'circle', d: 7.4, w: 12.0, h: 12.5, isSideEntryPort: false, heightMm: 15.0, desc: 'EC11 旋转编码器轴孔' },
      { id: 'pot-rk09-horiz', test: /RK097|WH148.*[-_]H|RV09.*[-_]H/i, shape: 'rect', d: 7.2, useCompDims: true, isSideEntryPort: true, heightMm: 12.0, desc: '卧式旋转电位器' },
      { id: 'pot-rk09-vert', test: /RK09K|RK09|RV09|WH148/i, shape: 'circle', d: 7.2, useCompDims: true, isSideEntryPort: false, heightMm: 12.0, desc: '旋转电位器轴孔' },
      { id: 'pot-trimpot-side', test: /3296X|3362X|3296P|3296Y/i, shape: 'rect', d: 2.8, useCompDims: true, isSideEntryPort: true, heightMm: 10.0, desc: '侧调微调电位器' },
      { id: 'pot-trimpot-smd', test: /RES-ADJ-SMD|3224W|TC33X|3314/i, shape: 'circle', d: 2.5, useCompDims: true, isSideEntryPort: false, heightMm: 2.5, desc: '贴片微调电位器调校孔' },
      { id: 'pot-trimpot-th', test: /3296W|3296|3362P|3362|RES-ADJ|POTENTIOMETER|电位器/i, shape: 'circle', d: 2.8, useCompDims: true, isSideEntryPort: false, heightMm: 10.0, desc: '微调电位器调校孔' },
    ];

    const DISPLAY_CUTOUT_LIBRARY = [
      { id: 'disp-7seg-fj2381', test: /FJ2381/i, shape: 'rect', aaW: 22.5, aaH: 10.0, fixedOrientation: true, heightMm: 7.2, desc: '3位数码管视窗 (0.28")' },
      { id: 'disp-7seg', test: /LED[-_]?SEG|SEG[-_]?TH|7[-_]?SEG/i, shape: 'rect', useBodyDims: true, heightMm: 7.2, desc: '数码管视窗' },
      { id: 'disp-0p91-oled', test: /HS91L02|0\.91/i, shape: 'rect', aaLong: 22.4, aaShort: 7.5, heightMm: 1.6, desc: '0.91" OLED 视窗' },
      { id: 'disp-0p99-tft', test: /GC9D01|0\.99/i, shape: 'rect', aaLong: 24.3, aaShort: 6.1, heightMm: 1.8, desc: '0.99" 条形 TFT 视窗' },
      { id: 'disp-0p96-oled', test: /OLED.*0\.96|0\.96.*12864|C9900033791/i, shape: 'rect', aaLong: 21.7, aaShort: 10.9, heightMm: 2.0, desc: '0.96" OLED 视窗' },
      { id: 'disp-0p96-lcd', test: /0\.96|HS096|HS96|RB096|12864/i, shape: 'rect', aaLong: 21.7, aaShort: 10.9, heightMm: 1.8, desc: '0.96" OLED/TFT 视窗' },
      { id: 'disp-1p14-tft', test: /1\.14|135X240/i, shape: 'rect', aaLong: 24.9, aaShort: 14.9, heightMm: 1.8, desc: '1.14" TFT 视窗' },
      { id: 'disp-1p3-oled', test: /1\.3IN|1\.3[-_]?(?:OLED|IPS|TFT)|SH1106/i, shape: 'rect', aaLong: 29.4, aaShort: 14.7, heightMm: 1.8, desc: '1.3" OLED/TFT 视窗' },
      { id: 'disp-1p47-tft', test: /1\.47/i, shape: 'rect', aaLong: 30.1, aaShort: 17.4, heightMm: 1.8, desc: '1.47" IPS 视窗' },
      { id: 'disp-1p54-tft', test: /1\.54|240X240/i, shape: 'rect', aaLong: 27.7, aaShort: 27.7, heightMm: 1.8, desc: '1.54" TFT 视窗' },
      { id: 'disp-2p0-tft', test: /2\.0[-_]?(?:TFT|IPS|LCD)|240X320/i, shape: 'rect', aaLong: 40.8, aaShort: 30.6, heightMm: 2.2, desc: '2.0" TFT 视窗' },
      { id: 'disp-generic', test: /OLED|TFT|LCD|SSD1306|ST7735|ST7789|ILI9341|ZJY_|(?:\d\.\d{1,2})\s*(?:寸|''|IN)|IPS/i, shape: 'rect', useBodyDims: true, heightMm: 1.8, desc: '显示屏视窗' },
    ];

    const ACOUSTIC_SENSOR_LIBRARY = [
      { id: 'buz-smd-4mm', cat: 'hole', test: /BUZ[-_]?SMD.*L4\.0/i, shape: 'circle', d: 2.0, heightMm: 2.0, exemptFromHeightFilter: true, applyTolerance: false, desc: '4mm 贴片蜂鸣器透音孔' },
      { id: 'buz-smd-5mm', cat: 'hole', test: /BUZ[-_]?SMD.*L5\.0/i, shape: 'circle', d: 2.4, heightMm: 2.5, exemptFromHeightFilter: true, applyTolerance: false, desc: '5mm 贴片蜂鸣器透音孔' },
      { id: 'buz-smd-7p5mm', cat: 'hole', test: /BUZ[-_]?SMD.*L7\.5/i, shape: 'circle', d: 3.2, heightMm: 3.0, exemptFromHeightFilter: true, applyTolerance: false, desc: '7.5mm 贴片蜂鸣器透音孔' },
      { id: 'buz-smd-9mm', cat: 'hole', test: /BUZ[-_]?SMD.*(?:FST-9018|L9\.0)/i, shape: 'circle', d: 3.8, heightMm: 4.5, exemptFromHeightFilter: true, applyTolerance: false, desc: '9mm 贴片蜂鸣器透音孔' },
      { id: 'buz-th-12mm', cat: 'hole', test: /BUZ[-_]?TH.*BD12\.0|BD12\.0.*BUZ/i, shape: 'circle', d: 4.5, heightMm: 9.5, exemptFromHeightFilter: true, applyTolerance: false, desc: '12mm 直插蜂鸣器透音孔' },
      { id: 'buz-generic', cat: 'hole', test: /(?:^|\s)BUZ[-_]|BUZZER|^BUZ\d*$|蜂鸣器/i, shape: 'circle', proportionalVent: true, heightMm: 3.5, exemptFromHeightFilter: true, applyTolerance: false, desc: '蜂鸣器透音孔' },
      { id: 'mic-mems', cat: 'hole', test: /MIC[-_]?SMD|MEMS[-_]?MIC|SPH0645|INMP441|ICS-43434|MP34DT|MSM261/i, shape: 'circle', d: 1.5, heightMm: 1.0, exemptFromHeightFilter: true, applyTolerance: false, desc: 'MEMS 麦克风拾音孔' },
      { id: 'opto-vl53', cat: 'led', test: /VL53L\d|VL6180/i, shape: 'rect', aaLong: 4.4, aaShort: 2.4, heightMm: 1.0, exemptFromHeightFilter: true, applyTolerance: true, desc: 'ToF 激光测距视窗' },
      { id: 'opto-als-ir', cat: 'led', test: /OPTO[-_]|APDS[-_]?99|VEML\d|BH1750|TSOP\d|IRM[-_]|LTR-?\d+/i, shape: 'rect', useBodyDims: true, heightMm: 1.2, exemptFromHeightFilter: true, applyTolerance: true, desc: '光学传感器视窗' },
      { id: 'sensor-env-baro', cat: 'hole', test: /BMP280|BMP388|BMP390|BME280|BME680|MS5611|LPS22|SHT3[015]|SHT4[015]|AHT2[01]|HDC1080|SGP30|SGP40|ENS160|SENSORM-SMD/i, shape: 'circle', d: 2.0, heightMm: 0.75, exemptFromHeightFilter: true, applyTolerance: false, desc: '环境/气压传感器透气孔' },
    ];

    const HOLE_CUTOUT_LIBRARY = [
      { id: 'hole-m5', test: /(?:^|[^A-Za-z0-9])M5(?:[^0-9.]|$)|SMTSO50\d+/i, d: 5.3, desc: 'M5 安装通孔' },
      { id: 'hole-m4', test: /(?:^|[^A-Za-z0-9])M4(?:[^0-9.]|$)|SMTSO40\d+/i, d: 4.3, desc: 'M4 安装通孔' },
      { id: 'hole-m3-pem', test: /SMTSO30\d+|(?:^|[^A-Za-z0-9])M3.*(?:铜柱|螺母|STANDOFF)/i, d: 3.2, desc: 'M3 压铆/铜柱安装孔' },
      { id: 'hole-m3', test: /(?:^|[^A-Za-z0-9])M3(?:[^0-9.]|$)|螺钉孔/i, d: 3.2, desc: 'M3 安装通孔' },
      { id: 'hole-m2p5', test: /(?:^|[^A-Za-z0-9])M2\.5|SMTSO25\d+/i, d: 2.7, desc: 'M2.5 安装通孔' },
      { id: 'hole-m2', test: /(?:^|[^A-Za-z0-9])M2(?:[^0-9.]|$)|TH_BD4\.0-D2\.0|SMTSO20\d+/i, d: 2.2, desc: 'M2 安装通孔' },
      { id: 'hole-generic', test: /MOUNT.*HOLE|MOUNTINGHOLE|NPTH|^HOLE|螺丝孔|机械孔|定位孔|螺钉孔|铜柱|SMTSO|TH_BD[\d.]+-D[\d.]+/i, d: null, desc: '安装通孔' },
    ];

    function matchLibraryEntry(lib, text) {
      if (!Array.isArray(lib)) return null;
      for (let i = 0; i < lib.length; i += 1) {
        const item = lib[i];
        if (item && item.test && item.test.test(text)) return item;
      }
      return null;
    }

    function isExcludedComponent(fp, fpUp, refUp, token) {
      if (EXCLUDED_REF_RE.test(refUp)) return true;
      if (EXCLUDED_TOKEN_RE.test(token)) return true;
      // Preserve explicit sensor/pot/switch footprints even if they share a generic prefix
      if (/SENSORM-SMD|OPTO-SMD|RES-ADJ|SW-SMD|SW-TH|KEY-SMD|KEY-TH|LED-SEG|LED-SMD|LED-TH/i.test(fpUp)) {
        return false;
      }
      return EXCLUDED_PACKAGE_RE.test(fp);
    }

    return {
      EXCLUDED_PACKAGE_RE,
      EXCLUDED_TOKEN_RE,
      EXCLUDED_REF_RE,
      LED_CUTOUT_LIBRARY,
      CONNECTOR_CUTOUT_LIBRARY,
      BUTTON_CUTOUT_LIBRARY,
      SWITCH_CUTOUT_LIBRARY,
      POT_ENCODER_LIBRARY,
      DISPLAY_CUTOUT_LIBRARY,
      ACOUSTIC_SENSOR_LIBRARY,
      HOLE_CUTOUT_LIBRARY,
      matchLibraryEntry,
      isExcludedComponent,
    };
  })();
