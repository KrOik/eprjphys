  // ===== About Workbench: 3D Package Catalog, Classification & Auto-Bind Planner =====
  const AboutExport3DCatalog = (() => {
    const DEFAULT_FORMAT = 'stl';
    const PCB_THICKNESS_MM = 1.6;
    const MIL_TO_MM = 1 / 39.37007874;

    const FORMATS = [
      {
        id: 'stl',
        ext: '.stl',
        label: 'STL (.stl)',
        mime: 'model/stl',
        directSupported: true,
        isStep: false,
        primaryActionLabel: '直接下载 STL 模型',
      },
      {
        id: 'stp',
        ext: '.stp',
        label: 'STEP (.stp)',
        mime: 'application/step',
        directSupported: true,
        isStep: true,
        primaryActionLabel: '下载包络 STEP (.stp)',
      },
      {
        id: 'step',
        ext: '.step',
        label: 'STEP (.step)',
        mime: 'application/step',
        directSupported: true,
        isStep: true,
        primaryActionLabel: '下载包络 STEP (.step)',
      },
      {
        id: 'obj',
        ext: '.obj',
        label: 'OBJ (.obj)',
        mime: 'model/obj',
        directSupported: true,
        isStep: false,
        primaryActionLabel: '直接下载 OBJ 模型',
      },
      {
        id: '3mf',
        ext: '.3mf',
        label: '3MF (.3mf)',
        mime: 'model/3mf',
        directSupported: true,
        isStep: false,
        primaryActionLabel: '直接下载 3MF 模型',
      },
    ];

    const FORMAT_MAP = Object.create(null);
    for (let i = 0; i < FORMATS.length; i += 1) {
      FORMAT_MAP[FORMATS[i].id] = FORMATS[i];
    }

    // Calibrated across 40 diverse real JLC/KiCad PCB projects (ordered most-specific first;
    // never matches generic -P2.54/-P1.27 IC/LED/transistor pitch suffixes or DO-214 SMA_L4 diodes as RF SMA).
    const STANDARD_3D_CATALOG = [
      // 1. Displays (must precede LED rules so OLED / LED-SEG never match single LED)
      {
        key: 'display-7seg',
        test: /LED[-_]?SEG|SEG[-_]?TH|7[-_]?SEG/i,
        cat: 'display',
        title: 'LED-7Seg-Numeric-Display',
        uuid: 'jlc3d-disp-7seg',
        defaultH: 7.2,
      },
      {
        key: 'display-oled-th',
        test: /OLED[-_]?TH/i,
        cat: 'display',
        title: 'OLED-Module-4P-Header',
        uuid: 'jlc3d-disp-oled-th',
        defaultH: 4.2,
      },
      {
        key: 'display-oled',
        test: /OLED|SSD1306|SH1106|12864/i,
        cat: 'display',
        title: 'OLED-0.96-FPC-Panel',
        uuid: 'jlc3d-disp-oled-fpc',
        defaultH: 2.0,
      },
      {
        key: 'display-tft-lcd',
        test: /\bTFT|[-_]TFT|\bIPS\b|\d\.\d+[-_]?IPS|\bLCD[-_]|GC9D01|ST7789|ILI9341|135X240|\d\.\d+寸/i,
        cat: 'display',
        title: 'TFT-IPS-LCD-Module',
        uuid: 'jlc3d-disp-tft-ips',
        defaultH: 2.4,
      },

      // 2. Optical / ToF / IR Sensors
      {
        key: 'opto-sensor',
        test: /OPTO[-_]?SMD|VL53L\w+|APDS[-_]?\d+|VEML\d+|ITR\d+/i,
        cat: 'led',
        title: 'Opto-ToF-Sensor-SMD',
        uuid: 'jlc3d-opto-tof-smd',
        defaultH: 1.1,
      },

      // 3. Multi-Pad RGB & THT / Side / SMD LEDs
      {
        key: 'led-rgb-5050',
        test: /WS2812|SK6812|APA102|LED.*5050|5050.*(?:LED|RGB)/i,
        cat: 'led',
        title: 'LED-RGB-5050-SMD',
        uuid: 'jlc3d-led-rgb-5050',
        defaultH: 1.6,
      },
      {
        key: 'led-rgb-3528',
        test: /LED.*3528|3528.*(?:LED|RGB)|PLCC[-_]?4.*LED/i,
        cat: 'led',
        title: 'LED-RGB-3528-SMD',
        uuid: 'jlc3d-led-rgb-3528',
        defaultH: 1.9,
      },
      {
        key: 'led-rgb-2020',
        test: /LED[-_]?SMD_4P-L2\.0|2020.*(?:LED|RGB)|(?:LED|RGB).*2020/i,
        cat: 'led',
        title: 'LED-RGB-2020-4P-SMD',
        uuid: 'jlc3d-led-rgb-2020',
        defaultH: 0.9,
      },
      {
        key: 'led-rgb-multipad',
        test: /LED[-_]?SMD_[346]P|1615.*(?:LED|RGB)|(?:LED|RGB).*1615|0606.*RGB|0404.*RGB|\bRGB[-_]?LED|\bLED[-_]?RGB/i,
        cat: 'led',
        title: 'LED-RGB-4P-SMD',
        uuid: 'jlc3d-led-rgb-4p',
        defaultH: 0.85,
      },
      {
        key: 'led-tht-5mm',
        test: /LED[-_]?TH.*(?:4P|5\.0|5MM|TJ-L3)|BD5\.0.*LED/i,
        cat: 'led',
        title: 'LED-THT-5mm-Dome',
        uuid: 'jlc3d-led-tht-5mm',
        defaultH: 8.6,
      },
      {
        key: 'led-tht-3mm',
        test: /LED[-_]?TH|BD3\.0/i,
        cat: 'led',
        title: 'LED-THT-3mm-Dome',
        uuid: 'jlc3d-led-tht-3mm',
        defaultH: 5.8,
      },
      {
        key: 'led-side-emit',
        test: /99-218|SIDE[-_]?LED/i,
        cat: 'led',
        title: 'LED-SideEmit-SMD',
        uuid: 'jlc3d-led-side-smd',
        defaultH: 1.2,
      },
      {
        key: 'led-0402',
        test: /LED.*0402|0402.*(?:LED|RGB)/i,
        cat: 'led',
        title: 'LED0402-SMD',
        uuid: 'jlc3d-led-0402-smd',
        defaultH: 0.5,
      },
      {
        key: 'led-0603',
        test: /LED.*0603|0603.*LED|LED[-_]?SMD_L1\.6/i,
        cat: 'led',
        title: 'LED0603-SMD',
        uuid: 'jlc3d-led-0603-smd',
        defaultH: 0.8,
      },
      {
        key: 'led-0805',
        test: /LED.*0805|0805.*LED/i,
        cat: 'led',
        title: 'LED0805-SMD',
        uuid: 'jlc3d-led-0805-smd',
        defaultH: 1.0,
      },
      {
        key: 'led-1206',
        test: /LED.*1206|1206.*LED/i,
        cat: 'led',
        title: 'LED1206-SMD',
        uuid: 'jlc3d-led-1206-smd',
        defaultH: 1.1,
      },
      {
        key: 'led-smd',
        test: /^LED[-_]|[-_]LED[-_]/i,
        cat: 'led',
        title: 'LED-SMD-Standard',
        uuid: 'jlc3d-led-smd-std',
        defaultH: 0.85,
      },

      // 4. DO-214 Power Diodes (must precede RF SMA so SMA_L4.3-W2.6 never matches coaxial SMA!)
      {
        key: 'diode-do214-sma',
        test: /SMA_L[345]\.|DO[-_]?214AC/i,
        cat: 'passive',
        title: 'Diode-SMA-DO214AC',
        uuid: 'jlc3d-diode-do214ac',
        defaultH: 2.2,
      },
      {
        key: 'diode-do214-smb-smc',
        test: /SMB_L[345]\.|SMC_L[567]\.|DO[-_]?214A[AB]/i,
        cat: 'passive',
        title: 'Diode-SMB-SMC-DO214',
        uuid: 'jlc3d-diode-do214ab',
        defaultH: 2.35,
      },

      // 5. High-Speed, Network, Video, Audio, RF, Card, FPC & Power Connectors
      {
        key: 'usb-type-c',
        test: /TYPE[-_]?C|USB[-_]?C|GT-USB-7010/i,
        cat: 'usb',
        title: 'USB-Type-C-16P-SMD',
        uuid: 'jlc3d-usb-typec-16p-smd',
        defaultH: 3.26,
      },
      {
        key: 'usb-micro',
        test: /MICRO[-_]?USB|USB[-_]?MICRO|U254-051/i,
        cat: 'usb',
        title: 'Micro-USB-5P-SMD',
        uuid: 'jlc3d-usb-micro-5p-smd',
        defaultH: 2.65,
      },
      {
        key: 'usb-mini',
        test: /MINI[-_]?USB|USB[-_]?MINI/i,
        cat: 'usb',
        title: 'Mini-USB-5P-SMD',
        uuid: 'jlc3d-usb-mini-5p-smd',
        defaultH: 3.9,
      },
      {
        key: 'usb-b',
        test: /USB[-_]?B[-_]/i,
        cat: 'usb',
        title: 'USB-B-Receptacle',
        uuid: 'jlc3d-usb-b-th',
        defaultH: 10.6,
      },
      {
        key: 'usb-a-receptacle',
        test: /USB[-_]?3\.0[-_]?A|USB[-_]?A[-_]?(?:TH|SMD)|AF90|USB-M-1|GT-USB-2020/i,
        cat: 'usb',
        title: 'USB-A-Receptacle',
        uuid: 'jlc3d-usb-a-rcpt',
        defaultH: 7.0,
      },
      {
        key: 'usb-a-plug',
        test: /USB[-_]?A|USB[-_]?PLUG|USB[-_]?MALE|USB[-_]?HOST/i,
        cat: 'usb',
        title: 'USB-A-Male-Plug',
        uuid: 'jlc3d-usb-a-male-plug',
        defaultH: 4.5,
      },
      {
        key: 'rj45-gang',
        test: /RJ45.*1X[248]|RCH56.*1X[248]/i,
        cat: 'connector',
        title: 'RJ45-MagJack-MultiPort',
        uuid: 'jlc3d-rj45-gang',
        defaultH: 13.6,
      },
      {
        key: 'rj45-single',
        test: /RJ45|HR911\d+|HR913\d+|LPJ411\w*|RJP-003|H865T|8P8C|\bSFP[-_]/i,
        cat: 'connector',
        title: 'RJ45-MagJack-Shielded',
        uuid: 'jlc3d-rj45-single',
        defaultH: 13.5,
      },
      {
        key: 'hdmi-dp',
        test: /HDMI|DISPLAYPORT|MINI[-_]?DP/i,
        cat: 'connector',
        title: 'HDMI-Receptacle-SMD',
        uuid: 'jlc3d-hdmi-smd',
        defaultH: 6.1,
      },
      {
        key: 'audio-jack',
        test: /AUDIO[-_]?(?:SMD|TH)|PJ-3\d{2}|3\.5MM.*JACK/i,
        cat: 'connector',
        title: 'Audio-Jack-3.5mm-PJ',
        uuid: 'jlc3d-audio-pj35',
        defaultH: 5.0,
      },
      {
        key: 'rf-ipex-ufl',
        test: /IPEX|U\.FL|BWIPX|MHF[-_]?[14]/i,
        cat: 'connector',
        title: 'RF-IPEX-UFL-SMD',
        uuid: 'jlc3d-rf-ipex-ufl',
        defaultH: 1.25,
      },
      {
        key: 'rf-sma-bnc',
        test: /SMA[-_](?:SMD|TH|KE)|BWSMA|SMA-KE|\bBNC[-_]/i,
        cat: 'connector',
        title: 'RF-SMA-Coax-Jack',
        uuid: 'jlc3d-rf-sma-jack',
        defaultH: 6.5,
      },
      {
        key: 'card-tf-sd',
        test: /TF[-_]?SMD|TF[-_]?PUSH|MICRO[-_]?SD|SD[-_]?CARD/i,
        cat: 'connector',
        title: 'TF-MicroSD-Push-Slot',
        uuid: 'jlc3d-tf-microsd',
        defaultH: 1.85,
      },
      {
        key: 'card-sim',
        test: /SIM[-_]?SMD|SIM[-_]?CARD|SMN-\d+|NANO[-_]?SIM/i,
        cat: 'connector',
        title: 'SIM-Card-Holder-SMD',
        uuid: 'jlc3d-sim-holder',
        defaultH: 1.45,
      },
      {
        key: 'fpc-ffc',
        test: /FPC[-_]?(?:SMD|TH)|FFC[-_]|FG0\.5/i,
        cat: 'connector',
        title: 'FPC-0.5mm-ZIF-SMD',
        uuid: 'jlc3d-fpc-0p5-zif',
        defaultH: 2.0,
      },
      {
        key: 'power-xt60',
        test: /XT60/i,
        cat: 'connector',
        title: 'Power-XT60-Connector',
        uuid: 'jlc3d-pwr-xt60',
        defaultH: 14.5,
      },
      {
        key: 'power-xt30',
        test: /XT30/i,
        cat: 'connector',
        title: 'Power-XT30-Connector',
        uuid: 'jlc3d-pwr-xt30',
        defaultH: 10.5,
      },
      {
        key: 'power-dc-jack',
        test: /DC[-_]?IN[-_]|DC-005|DC-0920|BARREL[-_]?JACK/i,
        cat: 'connector',
        title: 'DC-Power-Barrel-Jack',
        uuid: 'jlc3d-pwr-dc005',
        defaultH: 9.0,
      },
      {
        key: 'term-block-5mm',
        test: /KF301|WJ500V|MKDS|PHOENIX|TB[-_]?5\.0|\dP-P5\.0[08]/i,
        cat: 'connector',
        title: 'Terminal-Block-5.08mm',
        uuid: 'jlc3d-tb-5p08',
        defaultH: 10.2,
      },
      {
        key: 'term-vh-3p96',
        test: /HT396|VH[-_]?3\.96|P3\.96|B\dP-VH/i,
        cat: 'connector',
        title: 'Power-Header-VH-3.96mm',
        uuid: 'jlc3d-vh-3p96',
        defaultH: 9.8,
      },
      {
        key: 'term-smd-pushin',
        test: /2060-453|WAGO/i,
        cat: 'connector',
        title: 'Terminal-SMD-PushIn',
        uuid: 'jlc3d-term-pushin',
        defaultH: 4.5,
      },

      // 6. Interactive, Acoustic, Relay & Battery Components
      {
        key: 'encoder-ec11',
        test: /EC11|ENCODER/i,
        cat: 'encoder',
        title: 'Rotary-Encoder-EC11',
        uuid: 'jlc3d-enc-ec11',
        defaultH: 15.0,
      },
      {
        key: 'pot-rotary',
        test: /RK09\w*|RV09\w*|POT[-_]?TH/i,
        cat: 'pot',
        title: 'Potentiometer-Rotary-RK09',
        uuid: 'jlc3d-pot-rk09',
        defaultH: 12.5,
      },
      {
        key: 'trimpot-3296',
        test: /3296W?|RES-ADJ/i,
        cat: 'pot',
        title: 'Trimpot-3296W-MultiTurn',
        uuid: 'jlc3d-pot-3296w',
        defaultH: 10.0,
      },
      {
        key: 'dip-switch',
        test: /DSHP\d+|DIP[-_]?SW/i,
        cat: 'switch',
        title: 'SW-DIP-Switch-SMD',
        uuid: 'jlc3d-sw-dip-smd',
        defaultH: 2.4,
      },
      {
        key: 'slide-toggle-switch',
        test: /SS-12\w*|MSK[-_]?\d+|SIQ-02\w*|TM-2023|SLIDE[-_]?SW|TOGGLE/i,
        cat: 'switch',
        title: 'SW-Slide-Toggle',
        uuid: 'jlc3d-sw-slide-smd',
        defaultH: 4.2,
      },
      {
        key: 'tact-switch-th',
        test: /SW[-_]?TH|K2-1102/i,
        cat: 'button',
        title: 'SW-Tactile-THT-6x6',
        uuid: 'jlc3d-sw-tact-tht',
        defaultH: 5.0,
      },
      {
        key: 'tact-switch-smd',
        test: /SW[-_]?SMD|SW[-_]?TACT|\bTACT|\bTS[-_]\w+|YTSB\w*|(?:^|[^A-Za-z])KEY(?:[^A-Za-z0-9]|$)|(?:^|[^A-Za-z])BTN(?:[^A-Za-z0-9]|$)|BUTTON|PUSH/i,
        cat: 'button',
        title: 'SW-SMD_4P-L4.2-W3.3-H2.5',
        uuid: 'jlc3d-sw-tactile-smd',
        defaultH: 2.5,
      },
      {
        key: 'buzzer-th',
        test: /BUZ[-_]?TH|BD12\.0/i,
        cat: 'buzzer',
        title: 'Buzzer-THT-12mm',
        uuid: 'jlc3d-buz-th-12mm',
        defaultH: 9.5,
      },
      {
        key: 'buzzer-smd',
        test: /BUZ[-_]?SMD|FST-9018/i,
        cat: 'buzzer',
        title: 'Buzzer-SMD-Magnetic',
        uuid: 'jlc3d-buz-smd',
        defaultH: 3.0,
      },
      {
        key: 'mic-mems',
        test: /MIC[-_]?SMD|MEMS[-_]?MIC/i,
        cat: 'passive',
        title: 'MEMS-Microphone-SMD',
        uuid: 'jlc3d-mic-mems',
        defaultH: 1.0,
      },
      {
        key: 'relay',
        test: /RELAY[-_]|HFD4/i,
        cat: 'ic',
        title: 'Relay-Signal-HFD4',
        uuid: 'jlc3d-relay-hfd4',
        defaultH: 5.7,
      },
      {
        key: 'bat-18650',
        test: /18650|BH-18650/i,
        cat: 'connector',
        title: 'Battery-Holder-18650',
        uuid: 'jlc3d-bat-18650',
        defaultH: 21.0,
      },
      {
        key: 'bat-coin',
        test: /CR1220|CR2032|BAT[-_]?SMD/i,
        cat: 'connector',
        title: 'Coin-Cell-Holder-SMD',
        uuid: 'jlc3d-bat-coin',
        defaultH: 3.2,
      },

      // 7. Wire-to-Board Wafers (JST XH / PH / GH / SH / KF2510) & Explicit Headers (never greedy on bare 2.54!)
      {
        key: 'jst-xh254',
        test: /XH2\.?54|HX250\d+|XH-\d+A|WAFER-XH/i,
        cat: 'header',
        title: 'JST-XH2.54-Wafer',
        uuid: 'jlc3d-jst-xh254',
        defaultH: 7.0,
      },
      {
        key: 'jst-ph20-kf2510',
        test: /PH2\.?0|KF2510|B\d+B-PH/i,
        cat: 'header',
        title: 'Wafer-PH2.0-KF2510',
        uuid: 'jlc3d-jst-ph20',
        defaultH: 6.2,
      },
      {
        key: 'jst-gh-mx-1p25',
        test: /GH125|GH1\.25|53261-\d+|1\.25T-\d+|A1257\w*|MX1\.25|CONN-SMD_\d+P-P1\.25/i,
        cat: 'header',
        title: 'JST-GH-1.25mm-SMD',
        uuid: 'jlc3d-jst-gh125',
        defaultH: 3.2,
      },
      {
        key: 'jst-sh-1p0',
        test: /SH1\.0|A1002\w*|SR08|CONN-SMD_\d+P-P1\.00/i,
        cat: 'header',
        title: 'JST-SH-1.0mm-SMD',
        uuid: 'jlc3d-jst-sh10',
        defaultH: 2.9,
      },
      {
        key: 'hdr-idc-swd',
        test: /IDC[-_](?:SMD|TH)|BOX[-_]?HEADER|HDR[-_]M-2\.54_2X\d|SWD|JTAG/i,
        cat: 'header',
        title: 'HDR-M-2.54_2x5',
        uuid: 'jlc3d-hdr-2x5p-swd',
        defaultH: 5.08,
      },
      {
        key: 'hdr-1p27',
        test: /(?:HDR|HEADER|CONN)[-_](?:TH|SMD).*P1\.27|PIN[-_]?HEADER.*1\.27/i,
        cat: 'header',
        title: 'HDR-1.27mm-Header',
        uuid: 'jlc3d-hdr-1p27',
        defaultH: 4.2,
      },
      {
        key: 'hdr-2p00',
        test: /(?:HDR|HEADER|CONN)[-_](?:TH|SMD).*P2\.00|PIN[-_]?HEADER.*2\.00/i,
        cat: 'header',
        title: 'HDR-2.00mm-Header',
        uuid: 'jlc3d-hdr-2p00',
        defaultH: 6.3,
      },
      {
        key: 'socket-2p54-female',
        test: /HDR[-_](?:TH|SMD).*-V-F|HDR[-_](?:TH|SMD).*-H-F|FEMALE[-_]?HEADER/i,
        cat: 'header',
        title: 'Socket-2.54mm-Female',
        uuid: 'jlc3d-hdr-2p54-fem',
        defaultH: 8.5,
      },
      {
        key: 'pin-header-2p54',
        test: /HDR[-_](?:TH|SMD|M)|PIN[-_]?HEADER|J_2\.54|GPCA101|CONN[-_](?:TH|SMD)_\d+P-P2\.5[04]/i,
        cat: 'header',
        title: 'HDR-2.54mm-Vertical',
        uuid: 'jlc3d-hdr-2p54-vert',
        defaultH: 8.5,
      },

      // 8. Power Transistors, Electrolytic Caps, Power Inductors, Transformers, Crystals, Fuses, ICs
      {
        key: 'to-220-horiz',
        test: /TO[-_]?220.*HORIZ/i,
        cat: 'ic',
        title: 'TO-220-Horizontal-Tab',
        uuid: 'jlc3d-to220-horiz',
        defaultH: 4.8,
      },
      {
        key: 'to-220-vert',
        test: /TO[-_]?220/i,
        cat: 'ic',
        title: 'TO-220-3L-Vertical',
        uuid: 'jlc3d-to220-vert',
        defaultH: 15.2,
      },
      {
        key: 'to-252-263',
        test: /TO[-_]?252|TO[-_]?263|D2?PAK/i,
        cat: 'ic',
        title: 'TO-252-DPAK-SMD',
        uuid: 'jlc3d-to252-dpak',
        defaultH: 2.4,
      },
      {
        key: 'to-92',
        test: /TO[-_]?92/i,
        cat: 'ic',
        title: 'TO-92-3L-THT',
        uuid: 'jlc3d-to92-tht',
        defaultH: 5.2,
      },
      {
        key: 'sot-89',
        test: /SOT[-_]?89/i,
        cat: 'ic',
        title: 'SOT-89-3L-SMD',
        uuid: 'jlc3d-sot89-smd',
        defaultH: 1.5,
      },
      {
        key: 'cap-electrolytic-th',
        test: /CAP[-_]?TH|CP_RADIAL/i,
        cat: 'cap_cyl',
        title: 'Cap-Electrolytic-Radial',
        uuid: 'jlc3d-cap-elec-th',
        defaultH: 10.5,
      },
      {
        key: 'cap-polymer-smd',
        test: /CAP[-_]?SMD.*BD|CP_ELEC/i,
        cat: 'cap_cyl',
        title: 'Cap-Polymer-SMD-Can',
        uuid: 'jlc3d-cap-poly-smd',
        defaultH: 5.8,
      },
      {
        key: 'inductor-power-smd',
        test: /IND[-_]?SMD|PWR[-_]?IND|SRP\d+|CD\d{2}/i,
        cat: 'passive',
        title: 'Inductor-Power-Shielded',
        uuid: 'jlc3d-ind-pwr-smd',
        defaultH: 3.0,
      },
      {
        key: 'transformer-smd',
        test: /XFMR[-_]|TRANSFORMER/i,
        cat: 'ic',
        title: 'Transformer-Signal-SMD',
        uuid: 'jlc3d-xfmr-smd',
        defaultH: 4.2,
      },
      {
        key: 'antenna-chip',
        test: /ANT[-_]?SMD/i,
        cat: 'passive',
        title: 'Antenna-Chip-SMD',
        uuid: 'jlc3d-ant-chip-smd',
        defaultH: 1.2,
      },
      {
        key: 'fuse-smd',
        test: /^F(?:0402|0603|0805|1206|1812|2410)|FUSE/i,
        cat: 'passive',
        title: 'Fuse-Resettable-SMD',
        uuid: 'jlc3d-fuse-smd',
        defaultH: 1.1,
      },
      {
        key: 'xtal-smd',
        test: /3225|5032|XTAL|CRYSTAL|OSC[-_]?SMD|SMD-4_L/i,
        cat: 'passive',
        title: 'XTAL-SMD-4P',
        uuid: 'jlc3d-xtal-3225-4p',
        defaultH: 0.85,
      },
      {
        key: 'xtal-hc49',
        test: /HC[-_]?49/i,
        cat: 'passive',
        title: 'XTAL-HC49S',
        uuid: 'jlc3d-xtal-hc49s',
        defaultH: 3.6,
      },
      {
        key: 'ic-bga',
        test: /BGA[-_]?\d+|TFBGA|LFBGA|VFBGA|WLCSP/i,
        cat: 'ic',
        title: 'BGA-Package-SMD',
        uuid: 'jlc3d-ic-bga-std',
        defaultH: 1.2,
      },
      {
        key: 'ic-dip',
        test: /DIP[-_]\d+/i,
        cat: 'ic',
        title: 'DIP-ThroughHole-IC',
        uuid: 'jlc3d-ic-dip-th',
        defaultH: 4.2,
      },
      {
        key: 'lqfp',
        test: /LQFP[-_]?\d+|TQFP[-_]?\d+|PQFP[-_]?\d+|QFP[-_]?\d+/i,
        cat: 'ic',
        title: 'LQFP-SMD-Standard',
        uuid: 'jlc3d-ic-lqfp-std',
        defaultH: 1.6,
      },
      {
        key: 'tssop',
        test: /TSSOP[-_]?\d+|HTSSOP[-_]?\d+|SSOP[-_]?\d+/i,
        cat: 'ic',
        title: 'TSSOP-20_L6.5-W4.4-H1.15',
        uuid: 'jlc3d-ic-tssop-std',
        defaultH: 1.15,
      },
      {
        key: 'msop',
        test: /MSOP[-_]?\d+|VSSOP[-_]?\d+/i,
        cat: 'ic',
        title: 'MSOP-SMD-Standard',
        uuid: 'jlc3d-ic-msop-std',
        defaultH: 1.1,
      },
      {
        key: 'qfn',
        test: /QFN[-_]?\d+|UFQFPN|VQFN|DFN[-_]?\d+|WSON|LGA[-_]?\d+/i,
        cat: 'ic',
        title: 'QFN-SMD-Body',
        uuid: 'jlc3d-ic-qfn-std',
        defaultH: 0.9,
      },
      {
        key: 'sot-223',
        test: /SOT[-_]?223/i,
        cat: 'ic',
        title: 'SOT-223-3L',
        uuid: 'jlc3d-sot-223-3l',
        defaultH: 1.7,
      },
      {
        key: 'sot-23',
        test: /TSOT[-_]?23|SOT[-_]?23|SOT[-_]?363|SOT[-_]?353|SOT[-_]?563|SC[-_]?70/i,
        cat: 'ic',
        title: 'SOT-23-SMD',
        uuid: 'jlc3d-sot-23-smd',
        defaultH: 1.1,
      },
      {
        key: 'soic',
        test: /ESOP[-_]?\d+|SOIC[-_]?\d+|SOP[-_]?\d+|SO[-_]\d+/i,
        cat: 'ic',
        title: 'SOIC-SOP-SMD',
        uuid: 'jlc3d-ic-sop-std',
        defaultH: 1.55,
      },
      {
        key: 'sod-diode',
        test: /SOD[-_]?\d+|DO[-_]?214/i,
        cat: 'passive',
        title: 'SOD-123-Diode',
        uuid: 'jlc3d-diode-sod123',
        defaultH: 1.15,
      },
      {
        key: 'chip-0201',
        test: /0201|0603M/i,
        cat: 'passive',
        title: 'Chip-0201-SMD',
        uuid: 'jlc3d-chip-0201',
        defaultH: 0.3,
      },
      {
        key: 'chip-0402',
        test: /0402|1005M/i,
        cat: 'passive',
        title: 'Chip-0402-SMD',
        uuid: 'jlc3d-chip-0402',
        defaultH: 0.4,
      },
      {
        key: 'chip-0603',
        test: /0603|1608M/i,
        cat: 'passive',
        title: 'Chip-0603-SMD',
        uuid: 'jlc3d-chip-0603',
        defaultH: 0.55,
      },
      {
        key: 'chip-0805',
        test: /0805|2012M/i,
        cat: 'passive',
        title: 'Chip-0805-SMD',
        uuid: 'jlc3d-chip-0805',
        defaultH: 0.75,
      },
      {
        key: 'chip-1206',
        test: /1206|3216M/i,
        cat: 'passive',
        title: 'Chip-1206-SMD',
        uuid: 'jlc3d-chip-1206',
        defaultH: 0.95,
      },
      {
        key: 'chip-power',
        test: /1210|1812|2010|2512/i,
        cat: 'passive',
        title: 'Chip-Power-SMD',
        uuid: 'jlc3d-chip-pwr',
        defaultH: 1.1,
      },
    ];

    function sanitize3dStem(name) {
      return AboutGeometryUtils.sanitizeFileStem(name, { asciiOnly: true, fallback: 'PCB_3D_Model' });
    }

    function normalizeFormat(fmt) {
      const raw = String(fmt || DEFAULT_FORMAT).trim().toLowerCase().replace(/^\./, '');
      return FORMAT_MAP[raw] ? raw : DEFAULT_FORMAT;
    }

    function getFormatSpec(fmt) {
      return FORMAT_MAP[normalizeFormat(fmt)] || FORMAT_MAP[DEFAULT_FORMAT];
    }

    function isBottomLayer(layerRaw) {
      const s = String(layerRaw || '').trim().toLowerCase();
      return (
        s === 'bottom' ||
        s === 'bottomlayer' ||
        s === 'bottom layer' ||
        s === 'b.cu' ||
        s === '2' ||
        s.indexOf('bottom') >= 0 ||
        s.indexOf('back') >= 0 ||
        s.indexOf('背') >= 0 ||
        s.indexOf('底') >= 0
      );
    }

    function isPureMechanicalMountingHoleFootprint(ref, fp) {
      const combined = (ref + ' ' + fp).trim();
      return (
        /^(?:MH|H)\d+$/i.test(ref) && /HOLE|MOUNT|M[23456]|螺丝|定位|机械/i.test(fp) ||
        /MOUNTING[-_]?HOLE|NPTH[-_]?HOLE|(?:^|[\s:_])M[23456][-_]?(?:螺丝|定位孔|圆|VIA)|螺丝孔|机械孔|定位孔/i.test(combined)
      );
    }

    function isCustomOrTestPointFootprint(ref, fp, val) {
      const fpLow = fp.toLowerCase();
      const refLow = ref.toLowerCase();
      const combined = (ref + ' ' + fp + ' ' + val).toLowerCase();
      if (/^ant[-_]?smd/i.test(fp)) return false;
      return (
        /^tp\d|^fid|^logo/.test(refLow) ||
        /测试点|test[-_]?point|gen_tp|fiducial|mark[-_]?point|togo[-_]?mode|pogo[-_]?pad|bare[-_]?pad|solder[-_]?bridge|^boot\d*$/.test(fpLow) ||
        (/custom|pcb[-_]?ant|meander[-_]?ant/.test(combined))
      );
    }

    function parseFootprintHeightHintMm(fp) {
      // Extract explicit height encoded in JLC / vendor footprints like "-H13.5-" or "3.6x6.1x2.5"
      const mH = String(fp || '').match(/(?:^|[-_])H(\d+(?:\.\d+)?)(?:MM)?(?=[-_]|$)/i);
      if (mH) {
        const v = Number(mH[1]);
        if (Number.isFinite(v) && v >= 0.25 && v <= 35.0) return v;
      }
      const m3d = String(fp || '').match(/\d+(?:\.\d+)?x\d+(?:\.\d+)?x(\d+(?:\.\d+)?)/i);
      if (m3d) {
        const v2 = Number(m3d[1]);
        if (Number.isFinite(v2) && v2 >= 0.25 && v2 <= 35.0) return v2;
      }
      return null;
    }

    function inferCategoryFromRefAndFootprint(ref, fp, val, explicitCat) {
      const c = String(explicitCat || '').trim().toLowerCase();
      const validCats = ['usb', 'connector', 'header', 'button', 'switch', 'encoder', 'pot', 'display', 'buzzer', 'led', 'cap_cyl', 'ic', 'passive', 'hole'];
      if (validCats.indexOf(c) >= 0) return c;

      if (isPureMechanicalMountingHoleFootprint(ref, fp)) return 'hole';
      if (isCustomOrTestPointFootprint(ref, fp, val)) return 'hole';

      const probe = fp + ' ' + val + ' ' + ref;
      for (let i = 0; i < STANDARD_3D_CATALOG.length; i += 1) {
        if (STANDARD_3D_CATALOG[i].test.test(probe)) {
          return STANDARD_3D_CATALOG[i].cat;
        }
      }

      const combined = (ref + ' ' + fp + ' ' + val).toUpperCase();
      if (/^(?:MH\d|HOLE)/.test(combined)) return 'hole';
      if (/USB|TYPE[-_]?C/.test(combined)) return 'usb';
      if (/^ENC|EC11/.test(combined)) return 'encoder';
      if (/^VR\d|^RV\d|POT/.test(combined)) return 'pot';
      if (/^BUZ|^LS\d|^SPK/.test(combined)) return 'buzzer';
      if (/^SW|^KEY|^BTN/.test(combined)) return 'button';
      if (/^LED|^RGB/.test(combined)) return 'led';
      if (/^(?:J\d|P\d|CN\d|CON\d|X\d|FAN\d)/.test(ref.toUpperCase()) && !/CRYSTAL|XTAL|OSC/i.test(fp)) return 'header';
      if (/^(?:U\d|IC\d|Q\d)/.test(ref.toUpperCase())) return 'ic';
      return 'passive';
    }

    function resolveReadableFootprint(comp, hostEntry) {
      const fpName = String(comp && comp.footprint_name ? comp.footprint_name : '').trim();
      const fpRaw = String(comp && comp.footprint ? comp.footprint : '').trim();
      const hostFp = String(hostEntry && hostEntry.footprint ? hostEntry.footprint : '').trim();
      const pkg = String(comp && comp.package ? comp.package : '').trim();
      if (fpName && !/^[0-9a-f]{32}$/i.test(fpName)) return fpName;
      if (fpRaw && !/^[0-9a-f]{32}$/i.test(fpRaw)) return fpRaw;
      if (hostFp && !/^[0-9a-f]{32}$/i.test(hostFp)) return hostFp;
      return fpName || pkg || hostFp || fpRaw || 'SMD';
    }

    function matchStandardJlc3dPackage(comp) {
      const ref = String(comp.refdes || comp.ref || '').trim();
      const fp = resolveReadableFootprint(comp, null);
      const val = String(comp.value || '').trim();
      if (
        comp.customUnmatched === true ||
        comp.bindStatus === 'unmatched' ||
        comp.bindingStatus === 'unmatched' ||
        comp.bindStatus === 'fallback' ||
        isCustomOrTestPointFootprint(ref, fp, val)
      ) {
        if (!comp.autoBindModel && !comp.matchedModel && !comp.matched_3d_model && !(comp.autoBindMatch && comp.autoBindMatch.matched)) {
          return null;
        }
      }
      if (comp.autoBindMatch && typeof comp.autoBindMatch === 'object' && comp.autoBindMatch.matched) {
        const mTitle = String(comp.autoBindMatch.modelTitle || comp.autoBindMatch.standardPackage || fp);
        return {
          title: mTitle,
          uuid: String(comp.autoBindMatch.modelUuid || ('jlc3d-' + sanitize3dStem(mTitle).toLowerCase())),
          cat: inferCategoryFromRefAndFootprint(ref, fp, val, comp.category),
          defaultH: Number(comp.estimatedHeightMm || comp.heightMm || comp.height_mm) || parseFootprintHeightHintMm(fp) || 1.4,
        };
      }
      if (comp.autoBindModel || comp.matchedModel || comp.matched_3d_model) {
        const mTitle = String(comp.autoBindModel || comp.matchedModel || comp.matched_3d_model);
        return {
          title: mTitle,
          uuid: String(comp.autoBindUuid || comp.matchedUuid || comp.model_3d_uuid || ('jlc3d-' + sanitize3dStem(mTitle).toLowerCase())),
          cat: inferCategoryFromRefAndFootprint(ref, fp, val, comp.category),
          defaultH: Number(comp.estimatedHeightMm || comp.heightMm || comp.height_mm) || parseFootprintHeightHintMm(fp) || 1.4,
        };
      }

      const probe = fp + ' ' + val + ' ' + ref;
      const hintH = parseFootprintHeightHintMm(fp);
      const lcscRaw = String(
        comp.lcsc || comp.lcscPart || comp.lcsc_part || comp.supplier_part ||
        (comp.otherProperty && (comp.otherProperty['Supplier Part'] || comp.otherProperty['LCSC Part Name'])) || ''
      ).trim();
      const lcscMatch = (lcscRaw + ' ' + probe).match(/\b(C\d{4,8})\b/i);
      const lcscTag = lcscMatch ? (' [' + lcscMatch[1].toUpperCase() + ']') : '';

      // Guard: 2-pad diode with ref D* never matches RF SMA connector even if footprint says SMA
      const isTwoPadDiodeRef = /^D\d/i.test(ref) && /SMA/i.test(fp) && !/BWSMA|SMA-KE|SMA-SMD_|SMA-TH_/i.test(fp);
      if (isTwoPadDiodeRef) {
        return {
          title: 'Diode-SMA-DO214AC' + lcscTag,
          uuid: lcscMatch ? ('jlc3d-lcsc-' + lcscMatch[1].toLowerCase()) : 'jlc3d-diode-do214ac',
          cat: 'passive',
          defaultH: hintH || 2.2,
        };
      }

      for (let i = 0; i < STANDARD_3D_CATALOG.length; i += 1) {
        const rule = STANDARD_3D_CATALOG[i];
        if (rule.test.test(probe)) {
          let title = rule.title;
          if (rule.key === 'tssop' && !/TSSOP[-_]?20/i.test(fp)) {
            title = 'TSSOP-SMD-Package';
          }
          return {
            title: title + lcscTag,
            uuid: lcscMatch ? ('jlc3d-lcsc-' + lcscMatch[1].toLowerCase()) : rule.uuid,
            cat: rule.cat,
            defaultH: hintH || rule.defaultH,
          };
        }
      }
      if (lcscMatch) {
        const inferredCat = inferCategoryFromRefAndFootprint(ref, fp, val, comp.category);
        return {
          title: 'JLC-Lib-' + lcscMatch[1].toUpperCase(),
          uuid: 'jlc3d-lcsc-' + lcscMatch[1].toLowerCase(),
          cat: inferredCat,
          defaultH: Number(comp.estimatedHeightMm || comp.heightMm || comp.height_mm) || hintH || 1.2,
        };
      }
      if (/^SW\d|^KEY\d|^K\d/i.test(ref)) {
        return { title: 'SW-SMD_4P-L4.2-W3.3-H2.5', uuid: 'jlc3d-sw-tactile-smd', cat: 'button', defaultH: hintH || 2.5 };
      }
      if (/^(LED|RGB)\d/i.test(ref) || (/^D\d/i.test(ref) && /LED|RED|GRN|GREEN|BLU|BLUE|YEL|RGB/i.test(probe))) {
        return { title: 'LED0603-SMD', uuid: 'jlc3d-led-0603-smd', cat: 'led', defaultH: hintH || 0.8 };
      }
      if (/^J\d|^CN\d|^P\d|^CON\d/i.test(ref)) {
        return { title: 'Connector-Standard-Assy', uuid: 'jlc3d-conn-std', cat: 'connector', defaultH: hintH || 5.5 };
      }
      if (/^U\d|^IC\d|^Q\d/i.test(ref)) {
        return { title: 'IC-SMD-Standard', uuid: 'jlc3d-ic-smd-std', cat: 'ic', defaultH: hintH || 1.4 };
      }
      if (/^[RCLFB]\d/i.test(ref)) {
        return { title: 'Chip-0603-SMD', uuid: 'jlc3d-chip-0603', cat: 'passive', defaultH: hintH || 0.55 };
      }
      return null;
    }

    function computeBindingPlan(boardData, autoBindEnabled) {
      const board = boardData;
      const useAuto = Boolean(autoBindEnabled);
      if (!board || !board.loaded) {
        return {
          loaded: false,
          boardName: '未加载板卡',
          autoBind: useAuto,
          total: 0,
          originallyBound: 0,
          newlyMatched: 0,
          fallbackMeshCount: 0,
          unboundCount: 0,
          effectiveBound: 0,
          summaryText: '--',
          rows: [],
        };
      }

      let originallyBound = 0;
      let newlyMatched = 0;
      let fallbackMeshCount = 0;
      let unboundCount = 0;

      const rows = board.components.map(function (c) {
        const isKeyPart = c.category !== 'passive' && c.category !== 'cap_cyl';
        if (c.originallyBound) {
          originallyBound += 1;
          return {
            refdes: c.refdes,
            footprint: c.footprint,
            layer: c.layer,
            layerLabel: c.layerLabel,
            category: c.category,
            status: 'bound',
            statusLabel: '原生已绑',
            badgeClass: 'ok',
            modelTitle: c.nativeModelTitle,
            modelUuid: c.nativeModelUuid || ('native-' + sanitize3dStem(c.nativeModelTitle).toLowerCase()),
            priority: (c.category === 'usb' || c.category === 'connector' || c.category === 'display') ? 1 : (isKeyPart ? 3 : 5),
            comp: c,
          };
        }
        if (useAuto && c.matchedPackage) {
          newlyMatched += 1;
          return {
            refdes: c.refdes,
            footprint: c.footprint,
            layer: c.layer,
            layerLabel: c.layerLabel,
            category: c.category,
            status: 'matched',
            statusLabel: '自动匹配',
            badgeClass: 'info',
            modelTitle: c.matchedPackage,
            modelUuid: c.matchedUuid,
            priority: isKeyPart ? 0 : 4,
            comp: c,
          };
        }
        if (useAuto) {
          fallbackMeshCount += 1;
          const fbTitle = c.fallbackMesh === 'cylinder'
            ? ('圆柱包络 (D' + Math.min(c.w, c.h).toFixed(1) + 'x' + c.heightMm.toFixed(2) + ' mm)')
            : ('外廓包络 (' + c.w.toFixed(1) + 'x' + c.h.toFixed(1) + 'x' + c.heightMm.toFixed(1) + ' mm)');
          return {
            refdes: c.refdes,
            footprint: c.footprint,
            layer: c.layer,
            layerLabel: c.layerLabel,
            category: c.category,
            status: 'fallback',
            statusLabel: '包络占位',
            badgeClass: 'warn',
            modelTitle: fbTitle,
            modelUuid: '',
            priority: 2,
            comp: c,
          };
        }
        unboundCount += 1;
        return {
          refdes: c.refdes,
          footprint: c.footprint,
          layer: c.layer,
          layerLabel: c.layerLabel,
          category: c.category,
          status: 'unbound',
          statusLabel: '缺失未绑',
          badgeClass: 'skipped',
          modelTitle: '未绑定 3D 模型',
          modelUuid: '',
          priority: isKeyPart ? 0 : 2,
          comp: c,
        };
      });

      const catRank = {
        display: 0,
        connector: 1,
        header: 2,
        ic: 3,
        encoder: 4,
        pot: 5,
        button: 6,
        switch: 7,
        buzzer: 8,
        led: 9,
        usb: 10,
        hole: 11,
        cap_cyl: 12,
        passive: 13,
      };
      rows.sort(function (a, b) {
        if (a.priority !== b.priority) return a.priority - b.priority;
        const ca = catRank[a.category] != null ? catRank[a.category] : 15;
        const cb = catRank[b.category] != null ? catRank[b.category] : 15;
        if (ca !== cb) return ca - cb;
        return a.refdes.localeCompare(b.refdes, undefined, { numeric: true });
      });

      const total = rows.length;
      const effectiveBound = originallyBound + newlyMatched;
      const summaryText = '已绑定 ' + effectiveBound + '/' + total;

      return {
        loaded: true,
        boardName: board.boardName,
        autoBind: useAuto,
        total: total,
        originallyBound: originallyBound,
        newlyMatched: newlyMatched,
        fallbackMeshCount: fallbackMeshCount,
        unboundCount: unboundCount,
        effectiveBound: effectiveBound,
        summaryText: summaryText,
        rows: rows,
      };
    }

    function normalizeBoardData(raw, hostMap) {
      if (!raw) {
        return {
          loaded: false,
          boardName: '未加载板卡',
          fileStem: 'PCB_3D_Model',
          widthMm: 0,
          heightMm: 0,
          thicknessMm: PCB_THICKNESS_MM,
          bboxMm: [0, 0, 0, 0],
          exterior: [],
          cutouts: [],
          components: [],
        };
      }

      const meta = (raw.metadata && typeof raw.metadata === 'object') ? raw.metadata : {};
      const scene = (raw.scene && typeof raw.scene === 'object') ? raw.scene : raw;
      const bbox = Array.isArray(raw.bbox_mm) && raw.bbox_mm.length === 4
        ? raw.bbox_mm.map(Number)
        : (Array.isArray(meta.bbox_mm) && meta.bbox_mm.length === 4
          ? meta.bbox_mm.map(Number)
          : (Array.isArray(scene.bbox_mm) && scene.bbox_mm.length === 4
            ? scene.bbox_mm.map(Number)
            : null));

      if (!bbox || !(bbox[2] > bbox[0]) || !(bbox[3] > bbox[1])) {
        return {
          loaded: false,
          boardName: '未加载板卡',
          fileStem: 'PCB_3D_Model',
          widthMm: 0,
          heightMm: 0,
          thicknessMm: PCB_THICKNESS_MM,
          bboxMm: [0, 0, 0, 0],
          exterior: [],
          cutouts: [],
          components: [],
        };
      }

      const minX = Number.isFinite(bbox[0]) ? bbox[0] : 0;
      const minY = Number.isFinite(bbox[1]) ? bbox[1] : 0;
      const maxX = Number.isFinite(bbox[2]) ? bbox[2] : (minX + 48.0);
      const maxY = Number.isFinite(bbox[3]) ? bbox[3] : (minY + 20.0);
      const widthMm = Math.max(1.0, Number(raw.widthMm || raw.width_mm || meta.width_mm || (maxX - minX)));
      const heightMm = Math.max(1.0, Number(raw.heightMm || raw.height_mm || meta.height_mm || (maxY - minY)));
      const boardName = String(
        raw.boardName || raw.board_name || meta.name || raw.name || scene.board_name || '当前板卡'
      ).trim() || '当前板卡';

      const preferredStemSource =
        raw.exportStem ||
        (meta.shortName && /^[A-Za-z0-9._-]+$/.test(meta.shortName) ? meta.shortName.replace(/-/g, '') : '') ||
        meta.fileName ||
        (/dap[-_]?link/i.test(boardName) ? 'DAPLink' : boardName);
      const fileStem = sanitize3dStem(preferredStemSource);
      const thicknessMm = Number(raw.thicknessMm || raw.thickness_mm || meta.boardThicknessMm || PCB_THICKNESS_MM) || PCB_THICKNESS_MM;

      const rawComps = Array.isArray(raw.components3d) && raw.components3d.length > 0
        ? raw.components3d
        : (Array.isArray(raw.components) && raw.components.length > 0
          ? raw.components
          : (Array.isArray(scene.components) ? scene.components : []));

      let compUsesWorldOffset = false;
      if ((Math.abs(minX) > 1e-4 || Math.abs(minY) > 1e-4) && rawComps.length > 0) {
        let sumX = 0;
        let sumY = 0;
        let validN = 0;
        for (let i = 0; i < rawComps.length; i += 1) {
          const cx = Number(rawComps[i].x != null ? rawComps[i].x : rawComps[i].x_mm);
          const cy = Number(rawComps[i].y != null ? rawComps[i].y : rawComps[i].y_mm);
          if (Number.isFinite(cx) && Number.isFinite(cy)) {
            sumX += cx;
            sumY += cy;
            validN += 1;
          }
        }
        if (validN > 0) {
          const avgX = sumX / validN;
          const avgY = sumY / validN;
          const distWorld = Math.hypot(avgX - 0.5 * (minX + maxX), avgY - 0.5 * (minY + maxY));
          const distLocal = Math.hypot(avgX - 0.5 * widthMm, avgY - 0.5 * heightMm);
          compUsesWorldOffset = distWorld <= distLocal;
        }
      }

      let exterior = null;
      let outlineUsesWorld = (Math.abs(minX) > 1e-4 || Math.abs(minY) > 1e-4);
      if (scene.outline && Array.isArray(scene.outline.exterior) && scene.outline.exterior.length >= 3) {
        const pts = scene.outline.exterior;
        let extMinX = Infinity;
        let extMinY = Infinity;
        for (let i = 0; i < pts.length; i += 1) {
          const p = pts[i];
          if (Array.isArray(p) && p.length >= 2 && Number.isFinite(Number(p[0])) && Number.isFinite(Number(p[1]))) {
            if (Number(p[0]) < extMinX) extMinX = Number(p[0]);
            if (Number(p[1]) < extMinY) extMinY = Number(p[1]);
          }
        }
        outlineUsesWorld = (Math.abs(minX) > 1e-4 || Math.abs(minY) > 1e-4) &&
          Number.isFinite(extMinX) &&
          (Math.abs(extMinX - minX) + Math.abs(extMinY - minY) <= Math.abs(extMinX) + Math.abs(extMinY));
        exterior = [];
        for (let i = 0; i < pts.length; i += 1) {
          const p = pts[i];
          if (Array.isArray(p) && p.length >= 2) {
            const px = Number(p[0]) - (outlineUsesWorld ? minX : 0);
            const py = Number(p[1]) - (outlineUsesWorld ? minY : 0);
            if (Number.isFinite(px) && Number.isFinite(py)) {
              exterior.push([px, py]);
            }
          }
        }
      }
      if (!exterior || exterior.length < 3) {
        exterior = [
          [0, 0],
          [widthMm, 0],
          [widthMm, heightMm],
          [0, heightMm],
        ];
      }

      const cutouts = [];
      if (scene.outline && Array.isArray(scene.outline.cutouts)) {
        for (let i = 0; i < scene.outline.cutouts.length; i += 1) {
          const ring = scene.outline.cutouts[i];
          if (!Array.isArray(ring) || ring.length < 3) continue;
          const normRing = [];
          for (let k = 0; k < ring.length; k += 1) {
            const p = ring[k];
            if (Array.isArray(p) && p.length >= 2) {
              const px = Number(p[0]) - (outlineUsesWorld ? minX : 0);
              const py = Number(p[1]) - (outlineUsesWorld ? minY : 0);
              if (Number.isFinite(px) && Number.isFinite(py)) normRing.push([px, py]);
            }
          }
          if (normRing.length >= 3) cutouts.push(normRing);
        }
      }
      if (Array.isArray(raw.panelCutouts)) {
        for (let i = 0; i < raw.panelCutouts.length; i += 1) {
          const pc = raw.panelCutouts[i];
          if (!pc || pc.side !== 'both' || (pc.cat !== 'hole' && pc.category !== 'hole')) continue;
          const hx = Number(pc.localX != null ? pc.localX : (Number(pc.x) - minX));
          const hy = Number(pc.localY != null ? pc.localY : (Number(pc.y) - minY));
          const hr = Math.max(0.5, Number(pc.r || (pc.d ? pc.d * 0.5 : 1.1)));
          if (Number.isFinite(hx) && Number.isFinite(hy) &&
              hx - hr > 0.2 && hx + hr < widthMm - 0.2 &&
              hy - hr > 0.2 && hy + hr < heightMm - 0.2) {
            const hRing = [];
            for (let s = 0; s < 12; s += 1) {
              const th = (2 * Math.PI * s) / 12;
              hRing.push([hx + hr * Math.cos(th), hy + hr * Math.sin(th)]);
            }
            cutouts.push(hRing);
          }
        }
      } else if (Array.isArray(scene.pads)) {
        for (let i = 0; i < scene.pads.length; i += 1) {
          const pd = scene.pads[i];
          if (!pd || pd.ref || !(Number(pd.drill) >= 2.0)) continue;
          const hx = Number(pd.x) - minX;
          const hy = Number(pd.y) - minY;
          const hr = Number(pd.drill) * 0.5;
          if (Number.isFinite(hx) && Number.isFinite(hy) &&
              hx - hr > 0.2 && hx + hr < widthMm - 0.2 &&
              hy - hr > 0.2 && hy + hr < heightMm - 0.2) {
            const hRing = [];
            for (let s = 0; s < 12; s += 1) {
              const th = (2 * Math.PI * s) / 12;
              hRing.push([hx + hr * Math.cos(th), hy + hr * Math.sin(th)]);
            }
            cutouts.push(hRing);
          }
        }
      }

      const padLayersByRef = new Map();
      const padCountByRef = new Map();
      const maxDrillByRef = new Map();
      if (Array.isArray(scene.pads)) {
        for (let i = 0; i < scene.pads.length; i += 1) {
          const pd = scene.pads[i];
          if (!pd || !pd.ref) continue;
          const key = String(pd.ref).trim().toUpperCase();
          let mask = padLayersByRef.get(key) || 0;
          if (isBottomLayer(pd.layer)) mask |= 2;
          else mask |= 1;
          padLayersByRef.set(key, mask);
          padCountByRef.set(key, (padCountByRef.get(key) || 0) + 1);
          const dVal = Number(pd.drill) || 0;
          if (dVal > (maxDrillByRef.get(key) || 0)) {
            maxDrillByRef.set(key, dVal);
          }
        }
      }

      const components = [];
      for (let i = 0; i < rawComps.length; i += 1) {
        const c = rawComps[i];
        if (!c) continue;
        const ref = String(c.refdes || c.ref || ('C' + (i + 1))).trim();
        const refUpper = ref.toUpperCase();
        const hostEntry = hostMap ? hostMap.get(refUpper) : null;
        const fp = resolveReadableFootprint(c, hostEntry);
        const val = String(c.value || (hostEntry && hostEntry.value) || '').trim();
        const padCount = padCountByRef.get(refUpper) || 0;
        const maxDrill = maxDrillByRef.get(refUpper) || 0;

        const isMechMountHole = isPureMechanicalMountingHoleFootprint(ref, fp) &&
          (padCount <= 2 || /MOUNTING[-_]?HOLE|^M[23456][-_]?(?:螺丝|定位孔|圆|VIA)|螺丝孔|机械孔|定位孔/i.test(fp));
        const isTestPointOrCustom = !isMechMountHole && isCustomOrTestPointFootprint(ref, fp, val);
        const cat = inferCategoryFromRefAndFootprint(ref, fp, val, c.category);

        const hasLocalCoords = c.localX != null && c.localY != null &&
          Number.isFinite(Number(c.localX)) && Number.isFinite(Number(c.localY));
        const rawX = Number(c.x != null ? c.x : (c.x_mm != null ? c.x_mm : widthMm * 0.5));
        const rawY = Number(c.y != null ? c.y : (c.y_mm != null ? c.y_mm : heightMm * 0.5));
        const x = hasLocalCoords
          ? Number(c.localX)
          : ((Number.isFinite(rawX) ? rawX : widthMm * 0.5) - ((compUsesWorldOffset || Math.abs(minX) > 1e-4) ? minX : 0));
        const y = hasLocalCoords
          ? Number(c.localY)
          : ((Number.isFinite(rawY) ? rawY : heightMm * 0.5) - ((compUsesWorldOffset || Math.abs(minY) > 1e-4) ? minY : 0));

        const isPureMechanicalDrill = (isMechMountHole || (
          cat === 'hole' &&
          !isTestPointOrCustom &&
          c.subCategory !== 'test_point' &&
          !c.bindingStatus &&
          typeof c.bound !== 'boolean' &&
          typeof c.hasNative3d !== 'boolean'
        ));
        if (isPureMechanicalDrill) {
          const holeR = Math.max(0.6, Number(c.r || (maxDrill > 0 ? maxDrill * 0.5 : (c.drill ? c.drill * 0.5 : (c.w ? Math.min(c.w, c.h || c.w) * 0.35 : 1.5)))));
          if (x - holeR > 0.2 && x + holeR < widthMm - 0.2 && y - holeR > 0.2 && y + holeR < heightMm - 0.2) {
            const hRing = [];
            for (let s = 0; s < 12; s += 1) {
              const th = (2 * Math.PI * s) / 12;
              hRing.push([x + holeR * Math.cos(th), y + holeR * Math.sin(th)]);
            }
            cutouts.push(hRing);
          }
          continue;
        }

        const w = Math.max(0.5, Number(c.w || c.width_mm || c.widthMm || 2.0));
        const h = Math.max(0.5, Number(c.h || c.height_2d_mm || c.depthMm || 1.4));
        const fromSceneBuilder = Boolean(hasLocalCoords || c.footprintUuid || c.edaLayer || Array.isArray(c.graphics) || c.footprint_name !== undefined);
        const angle = fromSceneBuilder
          ? 0
          : (Number(c.angle != null ? c.angle : (c.angle_deg != null ? c.angle_deg : 0)) || 0);
        const bottom = isBottomLayer(c.layer || c.edaLayer || (hostEntry && hostEntry.layer));
        const padMask = padLayersByRef.get(refUpper) || 0;
        const straddlesBothSides = Boolean(c.straddlesBothSides || (cat === 'header' && padMask === 3));

        let originallyBound = false;
        const st = String(c.bindingStatus || c.bindStatus || c.status3d || c.binding_status || '').trim().toLowerCase();
        if (typeof c.bound === 'boolean') {
          originallyBound = c.bound;
        } else if (typeof c.hasNative3d === 'boolean') {
          originallyBound = c.hasNative3d;
        } else if (typeof c.has3dModel === 'boolean') {
          originallyBound = c.has3dModel;
        } else if (typeof c.has_3d_model === 'boolean') {
          originallyBound = c.has_3d_model;
        } else if (st) {
          originallyBound = (st === 'bound' || st === 'native' || st === 'ok');
        } else if (c.nativeModelUuid || c.model_3d_uuid || c.model3dUuid) {
          originallyBound = true;
        } else if (hostEntry) {
          originallyBound = Boolean(hostEntry.hasNative3d);
        } else if (isTestPointOrCustom) {
          originallyBound = false;
        } else {
          const isMultiPinMcuPkg = /TSSOP|LQFP|TQFP|QFP|QFN|BGA|DIP/i.test(fp);
          originallyBound = (
            cat === 'usb' ||
            cat === 'passive' ||
            cat === 'cap_cyl' ||
            (cat === 'ic' && !isMultiPinMcuPkg)
          );
        }

        const mergedComp = hostEntry && hostEntry.lcscPart && !c.lcscPart
          ? Object.assign({}, c, { lcscPart: hostEntry.lcscPart })
          : c;
        let matchedRule = null;
        if (!originallyBound) {
          if (st === 'unmatched' || st === 'fallback' || c.customUnmatched === true || isTestPointOrCustom) {
            matchedRule = null;
          } else {
            matchedRule = matchStandardJlc3dPackage(mergedComp);
          }
        }

        const hintH = parseFootprintHeightHintMm(fp);
        const spanMin = Math.min(w, h);
        const defaultHeightByCat = {
          usb: 3.26,
          connector: 8.5,
          header: 6.0,
          button: 2.5,
          switch: 3.8,
          encoder: 15.0,
          pot: 10.5,
          display: 2.4,
          buzzer: 4.5,
          led: 0.85,
          cap_cyl: Math.max(5.5, Math.min(16.0, spanMin * 1.1)),
          ic: 1.4,
          passive: /IND-SMD/i.test(fp) ? Math.max(1.8, Math.min(5.0, spanMin * 0.45)) : 0.55,
          hole: 0.15,
        }[cat] || 1.2;

        const heightMmComp = Math.max(
          0.12,
          Number(
            c.estimatedHeightMm ||
            c.heightMm ||
            c.height_mm ||
            c.z_mm ||
            hintH ||
            (matchedRule && matchedRule.defaultH) ||
            defaultHeightByCat
          )
        );

        const nativeTitle = String(
          c.nativeModelTitle ||
          (hostEntry && hostEntry.modelTitle) ||
          c.model3dTitle ||
          c.model_3d_title ||
          c.boundModel ||
          (originallyBound ? fp : '')
        ).trim();
        const nativeUuid = String(
          c.nativeModelUuid ||
          (hostEntry && hostEntry.modelUuid) ||
          c.model_3d_uuid ||
          c.model3dUuid ||
          ''
        ).trim();

        const fallbackShape = String(
          c.fallbackMesh || (isTestPointOrCustom ? 'cylinder' : 'bounding_box')
        );

        components.push({
          refdes: ref,
          footprint: fp,
          value: val,
          category: cat,
          padCount: padCount,
          layer: bottom ? 'Bottom' : 'Top',
          layerLabel: straddlesBothSides ? '双面跨接' : (bottom ? '底层' : '顶层'),
          straddlesBothSides: straddlesBothSides,
          fallbackMesh: fallbackShape,
          x: x,
          y: y,
          w: w,
          h: h,
          heightMm: heightMmComp,
          angle: angle,
          originallyBound: originallyBound,
          nativeModelTitle: nativeTitle || fp,
          nativeModelUuid: nativeUuid,
          matchedPackage: matchedRule ? matchedRule.title : null,
          matchedUuid: matchedRule ? matchedRule.uuid : null,
        });
      }

      return {
        loaded: true,
        boardName: boardName,
        fileStem: fileStem,
        widthMm: widthMm,
        heightMm: heightMm,
        thicknessMm: thicknessMm,
        bboxMm: [0, 0, widthMm, heightMm],
        exterior: exterior,
        cutouts: cutouts,
        components: components,
      };
    }

    return {
      DEFAULT_FORMAT: DEFAULT_FORMAT,
      PCB_THICKNESS_MM: PCB_THICKNESS_MM,
      MIL_TO_MM: MIL_TO_MM,
      FORMATS: FORMATS,
      FORMAT_MAP: FORMAT_MAP,
      STANDARD_3D_CATALOG: STANDARD_3D_CATALOG,
      normalizeFormat: normalizeFormat,
      getFormatSpec: getFormatSpec,
      isBottomLayer: isBottomLayer,
      isPureMechanicalMountingHoleFootprint: isPureMechanicalMountingHoleFootprint,
      isCustomOrTestPointFootprint: isCustomOrTestPointFootprint,
      parseFootprintHeightHintMm: parseFootprintHeightHintMm,
      inferCategoryFromRefAndFootprint: inferCategoryFromRefAndFootprint,
      resolveReadableFootprint: resolveReadableFootprint,
      matchStandardJlc3dPackage: matchStandardJlc3dPackage,
      normalizeBoardData: normalizeBoardData,
      computeBindingPlan: computeBindingPlan,
    };
  })();
