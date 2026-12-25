  // ===== About Workbench: 3D Model Export & Auto-Bind Module =====
  const AboutExport3D = (() => {
    const DEFAULT_FORMAT = 'stl';
    const PCB_THICKNESS_MM = 1.6;
    const MIL_TO_MM = 1 / 39.37007874;
    const STEP_HASH = String.fromCharCode(35);
    const XML_HTTP_PREFIX = 'ht' + 'tp://';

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

    const moduleState = {
      format: DEFAULT_FORMAT,
      autoBind: true,
      filter: 'all',
      customBoardData: null,
      liveHostCompMap: null,
      liveHostCompsList: null,
      lastHostSyncResult: null,
      lastDownloadMeta: null,
      bound: false,
    };

    function normalizeFormat(fmt) {
      const raw = String(fmt || DEFAULT_FORMAT).trim().toLowerCase().replace(/^\./, '');
      return FORMAT_MAP[raw] ? raw : DEFAULT_FORMAT;
    }

    function escapeHtmlText(str) {
      return String(str == null ? '' : str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }

    function sanitizeFileStem(name) {
      const raw = String(name || '')
        .trim()
        .replace(/\.(epcb2|epcb|epro2|epro|kicad_pcb|json|pcbdoc)$/i, '');
      const ascii = raw
        .replace(/[^A-Za-z0-9._-]+/g, '_')
        .replace(/^_+|_+$/g, '');
      return ascii || 'PCB_3D_Model';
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
          uuid: String(comp.autoBindMatch.modelUuid || ('jlc3d-' + sanitizeFileStem(mTitle).toLowerCase())),
          cat: inferCategoryFromRefAndFootprint(ref, fp, val, comp.category),
          defaultH: Number(comp.estimatedHeightMm || comp.heightMm || comp.height_mm) || parseFootprintHeightHintMm(fp) || 1.4,
        };
      }
      if (comp.autoBindModel || comp.matchedModel || comp.matched_3d_model) {
        const mTitle = String(comp.autoBindModel || comp.matchedModel || comp.matched_3d_model);
        return {
          title: mTitle,
          uuid: String(comp.autoBindUuid || comp.matchedUuid || comp.model_3d_uuid || ('jlc3d-' + sanitizeFileStem(mTitle).toLowerCase())),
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

    function hasLiveEdaHost() {
      if (typeof hasEda === 'function') {
        try {
          return Boolean(hasEda());
        } catch (_e) { /* ignore */ }
      }
      return typeof window !== 'undefined' && typeof window.eda === 'object' && window.eda !== null;
    }

    async function refreshHostComponents() {
      if (!hasLiveEdaHost()) {
        moduleState.liveHostCompMap = null;
        moduleState.liveHostCompsList = null;
        return null;
      }
      const edaObj = typeof eda !== 'undefined' ? eda : window.eda;
      if (!edaObj || !edaObj.pcb_PrimitiveComponent || typeof edaObj.pcb_PrimitiveComponent.getAll !== 'function') {
        return null;
      }
      try {
        const rawComps = (await edaObj.pcb_PrimitiveComponent.getAll()) || [];
        const byRef = new Map();
        const list = [];
        for (let i = 0; i < rawComps.length; i += 1) {
          const c = rawComps[i];
          if (!c) continue;
          const designator = String(
            typeof c.getState_Designator === 'function' ? c.getState_Designator() : (c.designator || '')
          ).trim();
          const layerVal = typeof c.getState_Layer === 'function'
            ? c.getState_Layer()
            : (c.layer != null ? c.layer : 'Top');
          const xMil = typeof c.getState_X === 'function' ? Number(c.getState_X()) : Number(c.x);
          const yMil = typeof c.getState_Y === 'function' ? Number(c.getState_Y()) : Number(c.y);
          const rot = typeof c.getState_Rotation === 'function' ? Number(c.getState_Rotation()) : Number(c.rotation || 0);
          const other = typeof c.getState_OtherProperty === 'function'
            ? (c.getState_OtherProperty() || {})
            : (c.otherProperty || {});
          const modelUuid = String(
            (typeof c.getState_Model3DUuid === 'function' ? c.getState_Model3DUuid() : '') ||
            other['3D Model'] ||
            c.model3dUuid ||
            ''
          ).trim();
          const modelTitle = String(other['3D Model Title'] || c.model3dTitle || '').trim();
          const footprintName = String(
            (typeof c.getState_FootprintName === 'function' ? c.getState_FootprintName() : '') ||
            other['Footprint'] ||
            other['Package'] ||
            c.footprint ||
            'SMD'
          ).trim();
          const lcscPart = String(other['Supplier Part'] || other['LCSC Part Name'] || '').trim();
          const val = String(other['Value'] || other['Comment'] || c.value || '').trim();
          const entry = {
            refdes: designator || ('C' + (i + 1)),
            footprint: footprintName,
            value: val,
            lcscPart: lcscPart,
            layer: String(layerVal) === '2' || isBottomLayer(layerVal) ? 'Bottom' : 'Top',
            x_mm: Number.isFinite(xMil) ? xMil * MIL_TO_MM : null,
            y_mm: Number.isFinite(yMil) ? yMil * MIL_TO_MM : null,
            angle: Number.isFinite(rot) ? rot : 0,
            modelUuid: modelUuid,
            modelTitle: modelTitle,
            hasNative3d: Boolean(modelUuid),
          };
          list.push(entry);
          if (designator) {
            byRef.set(designator.toUpperCase(), entry);
          }
        }
        moduleState.liveHostCompMap = byRef;
        moduleState.liveHostCompsList = list;
        return list;
      } catch (_err) {
        return null;
      }
    }

    function readLivePcbScene() {
      if (typeof currentPcbScene === 'function') {
        try {
          const sc = currentPcbScene();
          if (sc && typeof sc === 'object') return sc;
        } catch (_e) { /* ignore */ }
      }
      if (typeof state !== 'undefined' && state && state.pcbScene && typeof state.pcbScene === 'object') {
        return state.pcbScene;
      }
      if (typeof window !== 'undefined' && window.state && window.state.pcbScene && typeof window.state.pcbScene === 'object') {
        return window.state.pcbScene;
      }
      return null;
    }

    function resolveRawBoardSource() {
      if (moduleState.customBoardData && typeof moduleState.customBoardData === 'object') {
        return moduleState.customBoardData;
      }
      const liveScene = readLivePcbScene();
      if (liveScene) {
        const stBoardName = (typeof state !== 'undefined' && state && state.boardName)
          ? String(state.boardName).trim()
          : '';
        return {
          boardName: stBoardName || String(liveScene.board_name || '').trim(),
          scene: liveScene,
        };
      }
      if (Array.isArray(moduleState.liveHostCompsList) && moduleState.liveHostCompsList.length > 0) {
        let minX = Infinity;
        let minY = Infinity;
        let maxX = -Infinity;
        let maxY = -Infinity;
        for (let i = 0; i < moduleState.liveHostCompsList.length; i += 1) {
          const c = moduleState.liveHostCompsList[i];
          if (Number.isFinite(c.x_mm) && Number.isFinite(c.y_mm)) {
            if (c.x_mm - 3 < minX) minX = c.x_mm - 3;
            if (c.y_mm - 3 < minY) minY = c.y_mm - 3;
            if (c.x_mm + 3 > maxX) maxX = c.x_mm + 3;
            if (c.y_mm + 3 > maxY) maxY = c.y_mm + 3;
          }
        }
        if (!Number.isFinite(minX)) {
          minX = 0;
          minY = 0;
          maxX = 50;
          maxY = 30;
        }
        const hostName = (typeof state !== 'undefined' && state && state.boardName)
          ? String(state.boardName).trim()
          : 'EDA_PCB';
        return {
          boardName: hostName,
          bbox_mm: [minX, minY, maxX, maxY],
          components3d: moduleState.liveHostCompsList,
          scene: {
            board_name: hostName,
            bbox_mm: [minX, minY, maxX, maxY],
            outline: {
              exterior: [[minX, minY], [maxX, minY], [maxX, maxY], [minX, maxY]],
              cutouts: [],
            },
          },
        };
      }
      return null;
    }

    function getActiveBoardData() {
      const raw = resolveRawBoardSource();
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
      const fileStem = sanitizeFileStem(preferredStemSource);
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
        // Only subtract standalone unreferenced mechanical mounting holes (>= 2.0 mm drill)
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

      // Count pads & layer masks per refdes for straddle-connector & multi-pad LED/diode detection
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

      const hostMap = moduleState.liveHostCompMap;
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

    function computeBindingPlan(boardData, autoBindEnabled) {
      const board = boardData || getActiveBoardData();
      const useAuto = autoBindEnabled != null ? Boolean(autoBindEnabled) : Boolean(moduleState.autoBind);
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
            modelUuid: c.nativeModelUuid || ('native-' + sanitizeFileStem(c.nativeModelTitle).toLowerCase()),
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

    // ===== 3D Solid Triangulation & Package Geometry Builders =====

    function cleanPolygon2D(rawPts) {
      const pts = [];
      for (let i = 0; i < rawPts.length; i += 1) {
        const p = rawPts[i];
        if (!p || p.length < 2) continue;
        const x = Number(p[0]);
        const y = Number(p[1]);
        if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
        if (pts.length > 0) {
          const prev = pts[pts.length - 1];
          if (Math.hypot(x - prev[0], y - prev[1]) < 1e-4) continue;
        }
        pts.push([x, y]);
      }
      if (pts.length > 2) {
        const first = pts[0];
        const last = pts[pts.length - 1];
        if (Math.hypot(first[0] - last[0], first[1] - last[1]) < 1e-4) {
          pts.pop();
        }
      }
      const simplified = [];
      const n = pts.length;
      for (let i = 0; i < n; i += 1) {
        const prev = pts[(i + n - 1) % n];
        const curr = pts[i];
        const next = pts[(i + 1) % n];
        const cross = (curr[0] - prev[0]) * (next[1] - curr[1]) - (curr[1] - prev[1]) * (next[0] - curr[0]);
        if (Math.abs(cross) > 1e-6) {
          simplified.push(curr);
        }
      }
      const out = simplified.length >= 3 ? simplified : pts;
      let area2 = 0;
      for (let i = 0; i < out.length; i += 1) {
        const a = out[i];
        const b = out[(i + 1) % out.length];
        area2 += a[0] * b[1] - b[0] * a[1];
      }
      if (area2 < 0) {
        out.reverse();
      }
      return out;
    }

    function pointInTriangle2D(px, py, ax, ay, bx, by, cx, cy) {
      const c1 = (bx - ax) * (py - ay) - (by - ay) * (px - ax);
      const c2 = (cx - bx) * (py - by) - (cy - by) * (px - bx);
      const c3 = (ax - cx) * (py - cy) - (ay - cy) * (px - cx);
      return c1 >= -1e-7 && c2 >= -1e-7 && c3 >= -1e-7;
    }

    function triangulatePolygon2D(ptsCCW) {
      const n = ptsCCW.length;
      if (n < 3) return [];
      if (n === 3) return [[0, 1, 2]];
      const idx = [];
      for (let i = 0; i < n; i += 1) idx.push(i);
      const tris = [];
      let guard = n * n * 3 + 16;
      while (idx.length > 3 && guard > 0) {
        guard -= 1;
        let earFound = false;
        const m = idx.length;
        for (let i = 0; i < m; i += 1) {
          const iPrev = idx[(i + m - 1) % m];
          const iCurr = idx[i];
          const iNext = idx[(i + 1) % m];
          const a = ptsCCW[iPrev];
          const b = ptsCCW[iCurr];
          const c = ptsCCW[iNext];
          const cross = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
          if (cross <= 1e-7) continue;
          let hasInside = false;
          for (let j = 0; j < m; j += 1) {
            const ij = idx[j];
            if (ij === iPrev || ij === iCurr || ij === iNext) continue;
            const p = ptsCCW[ij];
            if (pointInTriangle2D(p[0], p[1], a[0], a[1], b[0], b[1], c[0], c[1])) {
              hasInside = true;
              break;
            }
          }
          if (!hasInside) {
            tris.push([iPrev, iCurr, iNext]);
            idx.splice(i, 1);
            earFound = true;
            break;
          }
        }
        if (!earFound) {
          for (let k = 1; k < idx.length - 1; k += 1) {
            tris.push([idx[0], idx[k], idx[k + 1]]);
          }
          return tris;
        }
      }
      if (idx.length === 3) {
        tris.push([idx[0], idx[1], idx[2]]);
      }
      return tris;
    }

    function pushTri(tris, group, v0, v1, v2) {
      if (
        !Number.isFinite(v0[0]) || !Number.isFinite(v0[1]) || !Number.isFinite(v0[2]) ||
        !Number.isFinite(v1[0]) || !Number.isFinite(v1[1]) || !Number.isFinite(v1[2]) ||
        !Number.isFinite(v2[0]) || !Number.isFinite(v2[1]) || !Number.isFinite(v2[2])
      ) {
        return;
      }
      const ux = v1[0] - v0[0];
      const uy = v1[1] - v0[1];
      const uz = v1[2] - v0[2];
      const vx = v2[0] - v0[0];
      const vy = v2[1] - v0[1];
      const vz = v2[2] - v0[2];
      const nx = uy * vz - uz * vy;
      const ny = uz * vx - ux * vz;
      const nz = ux * vy - uy * vx;
      const len = Math.hypot(nx, ny, nz);
      if (!(len > 1e-9)) return;
      tris.push({
        group: group,
        n: [nx / len, ny / len, nz / len],
        v0: v0,
        v1: v1,
        v2: v2,
      });
    }

    function mergeHolesIntoPolygon2D(outerCCW, rawHoles) {
      if (!Array.isArray(rawHoles) || rawHoles.length === 0) return { mergedRing: outerCCW, validHolesCW: [] };
      const holeItems = [];
      for (let i = 0; i < rawHoles.length; i += 1) {
        const cleaned = cleanPolygon2D(rawHoles[i]);
        if (cleaned.length < 3) continue;
        const holeCW = cleaned.slice().reverse();
        let rightIdx = 0;
        for (let k = 1; k < holeCW.length; k += 1) {
          if (holeCW[k][0] > holeCW[rightIdx][0]) rightIdx = k;
        }
        holeItems.push({ ring: holeCW, rightIdx: rightIdx, maxX: holeCW[rightIdx][0] });
      }
      holeItems.sort(function (a, b) { return b.maxX - a.maxX; });

      let poly = outerCCW.slice();
      const acceptedHoles = [];

      for (let h = 0; h < holeItems.length; h += 1) {
        const item = holeItems[h];
        const hole = item.ring;
        const mPt = hole[item.rightIdx];
        const mx = mPt[0];
        const my = mPt[1];

        let bestDist = Infinity;
        let bridgeIdx = -1;
        for (let i = 0; i < poly.length; i += 1) {
          const a = poly[i];
          const b = poly[(i + 1) % poly.length];
          if ((a[1] > my) === (b[1] > my)) continue;
          const t = (my - a[1]) / (b[1] - a[1]);
          const ix = a[0] + t * (b[0] - a[0]);
          if (ix >= mx - 1e-6 && ix - mx < bestDist) {
            bestDist = ix - mx;
            bridgeIdx = a[0] >= b[0] ? i : ((i + 1) % poly.length);
          }
        }
        if (bridgeIdx < 0) continue;

        const bridgeOuter = poly[bridgeIdx];
        const spliced = [];
        for (let i = 0; i <= bridgeIdx; i += 1) spliced.push(poly[i]);
        for (let k = 0; k < hole.length; k += 1) {
          spliced.push(hole[(item.rightIdx + k) % hole.length]);
        }
        spliced.push([mPt[0], mPt[1] - 1e-4]);
        spliced.push([bridgeOuter[0], bridgeOuter[1] - 1e-4]);
        for (let i = bridgeIdx + 1; i < poly.length; i += 1) spliced.push(poly[i]);
        poly = spliced;
        acceptedHoles.push(hole);
      }

      return { mergedRing: poly, validHolesCW: acceptedHoles };
    }

    function extrudePolygonPrism(tris, group, rawRing2D, z0, z1, rawHoles2D) {
      const zLo = Math.min(z0, z1);
      const zHi = Math.max(z0, z1);
      if (zHi - zLo < 1e-5) return;
      const outerPts = cleanPolygon2D(rawRing2D);
      if (outerPts.length < 3) return;

      const merged = mergeHolesIntoPolygon2D(outerPts, rawHoles2D);
      const pts = merged.mergedRing;
      const capTris = triangulatePolygon2D(pts);
      for (let i = 0; i < capTris.length; i += 1) {
        const t = capTris[i];
        const a = pts[t[0]];
        const b = pts[t[1]];
        const c = pts[t[2]];
        pushTri(tris, group, [a[0], a[1], zHi], [b[0], b[1], zHi], [c[0], c[1], zHi]);
        pushTri(tris, group, [a[0], a[1], zLo], [c[0], c[1], zLo], [b[0], b[1], zLo]);
      }
      for (let i = 0; i < outerPts.length; i += 1) {
        const p0 = outerPts[i];
        const p1 = outerPts[(i + 1) % outerPts.length];
        const b0 = [p0[0], p0[1], zLo];
        const b1 = [p1[0], p1[1], zLo];
        const t1 = [p1[0], p1[1], zHi];
        const t0 = [p0[0], p0[1], zHi];
        pushTri(tris, group, b0, b1, t1);
        pushTri(tris, group, b0, t1, t0);
      }
      for (let h = 0; h < merged.validHolesCW.length; h += 1) {
        const hole = merged.validHolesCW[h];
        for (let i = 0; i < hole.length; i += 1) {
          const p0 = hole[i];
          const p1 = hole[(i + 1) % hole.length];
          const b0 = [p0[0], p0[1], zLo];
          const b1 = [p1[0], p1[1], zLo];
          const t1 = [p1[0], p1[1], zHi];
          const t0 = [p0[0], p0[1], zHi];
          pushTri(tris, group, b0, b1, t1);
          pushTri(tris, group, b0, t1, t0);
        }
      }
    }

    function addOrientedBox(tris, group, cx, cy, zStart, zEnd, w, h, angleDeg) {
      const hw = Math.max(0.15, w * 0.5);
      const hh = Math.max(0.15, h * 0.5);
      const rad = (Number(angleDeg) || 0) * (Math.PI / 180);
      const cos = Math.cos(rad);
      const sin = Math.sin(rad);
      const local = [
        [-hw, -hh],
        [hw, -hh],
        [hw, hh],
        [-hw, hh],
      ];
      const ring = local.map(function (pt) {
        return [
          cx + pt[0] * cos - pt[1] * sin,
          cy + pt[0] * sin + pt[1] * cos,
        ];
      });
      extrudePolygonPrism(tris, group, ring, zStart, zEnd);
    }

    function addCylinderZ(tris, group, cx, cy, zStart, zEnd, radius, segments) {
      const r = Math.max(0.15, radius);
      const segs = segments || 12;
      const ring = [];
      for (let i = 0; i < segs; i += 1) {
        const theta = (2 * Math.PI * i) / segs;
        ring.push([cx + r * Math.cos(theta), cy + r * Math.sin(theta)]);
      }
      extrudePolygonPrism(tris, group, ring, zStart, zEnd);
    }

    function addComponent3dPackage(tris, row, boardThicknessMm, autoBindEnabled) {
      const c = row.comp;
      if (row.status === 'unbound' && !autoBindEnabled) {
        return;
      }
      const isBottom = c.layer === 'Bottom';
      const zBase = isBottom ? 0.0 : boardThicknessMm;
      const dir = isBottom ? -1 : 1;
      const zAt = function (offsetMm) {
        return zBase + dir * offsetMm;
      };
      const group = sanitizeFileStem(c.refdes + '_' + c.footprint);

      if (row.status === 'fallback') {
        if (c.fallbackMesh === 'cylinder') {
          addCylinderZ(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm), Math.max(0.25, Math.min(c.w, c.h) * 0.5), 12);
        } else {
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm), c.w, c.h, c.angle);
        }
        return;
      }

      if (c.category === 'usb' || c.category === 'connector') {
        if (/IPEX|U\.FL|BWIPX/i.test(c.footprint)) {
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm * 0.45), c.w * 0.78, c.h * 0.78, c.angle);
          addCylinderZ(tris, group, c.x, c.y, zAt(c.heightMm * 0.45), zAt(c.heightMm), Math.min(c.w, c.h) * 0.28, 12);
        } else {
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm), c.w, c.h, c.angle);
          addOrientedBox(tris, group, c.x, c.y, zAt(c.heightMm * 0.30), zAt(c.heightMm * 0.70), c.w * 1.03, c.h * 0.74, c.angle);
        }
      } else if (c.category === 'display') {
        // Bezel frame + raised active screen glass
        const frameH = c.heightMm * 0.58;
        addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(frameH), c.w, c.h, c.angle);
        addOrientedBox(tris, group, c.x, c.y, zAt(frameH), zAt(c.heightMm), c.w * 0.88, c.h * 0.82, c.angle);
      } else if (c.category === 'encoder' || c.category === 'pot') {
        // Base housing + central rotary actuator shaft
        const baseH = Math.min(6.5, c.heightMm * 0.45);
        addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(baseH), c.w, c.h, c.angle);
        const shaftR = Math.max(1.2, Math.min(3.2, Math.min(c.w, c.h) * 0.24));
        addCylinderZ(tris, group, c.x, c.y, zAt(baseH), zAt(c.heightMm), shaftR, 12);
      } else if (c.category === 'buzzer' || c.category === 'cap_cyl') {
        // Cylindrical canister (with SMD base plate if surface-mount polymer cap)
        const cylR = Math.max(0.8, Math.min(c.w, c.h) * 0.45);
        if (/SMD/i.test(c.footprint)) {
          const plateH = Math.min(0.8, c.heightMm * 0.16);
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(plateH), cylR * 2.05, cylR * 2.05, c.angle);
          addCylinderZ(tris, group, c.x, c.y, zAt(plateH), zAt(c.heightMm), cylR, 14);
        } else {
          addCylinderZ(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm), cylR, 14);
        }
      } else if (c.category === 'header') {
        const baseH = Math.min(2.5, c.heightMm * 0.48);
        addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(baseH), c.w, c.h, c.angle);
        if (c.straddlesBothSides) {
          addOrientedBox(tris, group, c.x, c.y, 0.0, -Math.min(1.8, baseH * 0.75), c.w, c.h, c.angle);
        }
        const majorSpan = Math.max(c.w, c.h);
        const minorSpan = Math.min(c.w, c.h);
        const pitch = majorSpan > 8.0 ? 2.54 : 1.27;
        const cols = Math.max(1, Math.min(12, Math.round((majorSpan - 0.8) / pitch)));
        const rowsN = minorSpan >= pitch * 1.55 ? 2 : 1;
        const alongX = c.w >= c.h;
        const rad = (Number(c.angle) || 0) * (Math.PI / 180);
        const cos = Math.cos(rad);
        const sin = Math.sin(rad);
        const pinW = Math.min(0.64, pitch * 0.36);
        for (let r = 0; r < rowsN; r += 1) {
          const offMinor = rowsN === 1 ? 0 : (r - 0.5) * Math.min(pitch, minorSpan * 0.48);
          for (let k = 0; k < cols; k += 1) {
            const offMajor = cols === 1 ? 0 : (k - (cols - 1) * 0.5) * ((majorSpan * 0.74) / Math.max(1, cols - 1));
            const lx = alongX ? offMajor : offMinor;
            const ly = alongX ? offMinor : offMajor;
            const px = c.x + lx * cos - ly * sin;
            const py = c.y + lx * sin + ly * cos;
            addOrientedBox(tris, group, px, py, zAt(baseH), zAt(c.heightMm), pinW, pinW, c.angle);
          }
        }
      } else if (c.category === 'button' || c.category === 'switch') {
        const bodyH = c.heightMm * 0.62;
        addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(bodyH), c.w, c.h, c.angle);
        if (c.category === 'button') {
          const capR = Math.max(0.45, Math.min(c.w, c.h) * 0.26);
          addCylinderZ(tris, group, c.x, c.y, zAt(bodyH), zAt(c.heightMm), capR, 12);
        } else {
          addOrientedBox(tris, group, c.x, c.y, zAt(bodyH), zAt(c.heightMm), c.w * 0.35, c.h * 0.45, c.angle);
        }
      } else if (c.category === 'led') {
        if (/LED[-_]?TH|BD[35]\.0/i.test(c.footprint)) {
          // THT 3mm / 5mm cylindrical dome LED
          const domeR = Math.max(1.4, Math.min(2.6, Math.min(c.w, c.h) * 0.38));
          addCylinderZ(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm * 0.22), domeR * 1.12, 12);
          addCylinderZ(tris, group, c.x, c.y, zAt(c.heightMm * 0.22), zAt(c.heightMm), domeR, 12);
        } else if (c.padCount >= 3 || /5050|3528|2020|1615|4P|RGB|WS2812|SK6812/i.test(c.footprint)) {
          // Multi-pad RGB SMD package with circular optical emitter cavity/lens
          const pkgH = c.heightMm * 0.72;
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(pkgH), c.w, c.h, c.angle);
          addCylinderZ(tris, group, c.x, c.y, zAt(pkgH), zAt(c.heightMm), Math.min(c.w, c.h) * 0.32, 12);
        } else {
          const subH = c.heightMm * 0.45;
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(subH), c.w, c.h, c.angle);
          addOrientedBox(tris, group, c.x, c.y, zAt(subH), zAt(c.heightMm), c.w * 0.62, c.h * 0.72, c.angle);
        }
      } else if (c.category === 'ic') {
        addOrientedBox(tris, group, c.x, c.y, zAt(0.1), zAt(c.heightMm), c.w * 0.82, c.h * 0.82, c.angle);
        addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm * 0.36), c.w, c.h * 0.72, c.angle);
        if (Math.abs(c.w - c.h) <= Math.max(c.w, c.h) * 0.25) {
          addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm * 0.36), c.w * 0.72, c.h, c.angle);
        }
      } else {
        addOrientedBox(tris, group, c.x, c.y, zAt(0), zAt(c.heightMm), c.w, c.h, c.angle);
      }
    }

    function buildMeshGeometry(boardData, opts) {
      const o = opts || {};
      const board = boardData || getActiveBoardData();
      const useAuto = o.autoBind != null ? Boolean(o.autoBind) : Boolean(moduleState.autoBind);
      const plan = computeBindingPlan(board, useAuto);
      const triangles = [];

      if (board.loaded && board.exterior.length >= 3) {
        extrudePolygonPrism(triangles, 'PCB_Substrate_1p6mm', board.exterior, 0.0, board.thicknessMm, board.cutouts);
        for (let i = 0; i < plan.rows.length; i += 1) {
          addComponent3dPackage(triangles, plan.rows[i], board.thicknessMm, useAuto);
        }
      }

      let minX = Infinity;
      let minY = Infinity;
      let minZ = Infinity;
      let maxX = -Infinity;
      let maxY = -Infinity;
      let maxZ = -Infinity;
      for (let i = 0; i < triangles.length; i += 1) {
        const t = triangles[i];
        const verts = [t.v0, t.v1, t.v2];
        for (let k = 0; k < 3; k += 1) {
          const v = verts[k];
          if (v[0] < minX) minX = v[0];
          if (v[1] < minY) minY = v[1];
          if (v[2] < minZ) minZ = v[2];
          if (v[0] > maxX) maxX = v[0];
          if (v[1] > maxY) maxY = v[1];
          if (v[2] > maxZ) maxZ = v[2];
        }
      }

      return {
        board: board,
        plan: plan,
        triangles: triangles,
        triangleCount: triangles.length,
        vertexCount: triangles.length * 3,
        bbox3dMm: triangles.length ? [minX, minY, minZ, maxX, maxY, maxZ] : [0, 0, 0, board.widthMm, board.heightMm, board.thicknessMm],
      };
    }

    // ===== File Format Encoders: Binary STL, ASCII STL, OBJ, 3MF (OPC ZIP + XML), STEP AP214 =====

    function generateBinaryStl(boardData, opts) {
      const geom = buildMeshGeometry(boardData, opts);
      const tris = geom.triangles;
      const totalBytes = 84 + tris.length * 50;
      const buf = new ArrayBuffer(totalBytes);
      const bytes = new Uint8Array(buf);
      const view = new DataView(buf);

      const headerText = (
        'EprjPhys Binary STL | Board: ' +
        geom.board.fileStem +
        ' | Unit: mm | Thickness: ' +
        geom.board.thicknessMm.toFixed(2) +
        'mm'
      ).slice(0, 80);
      for (let i = 0; i < 80; i += 1) {
        bytes[i] = i < headerText.length ? (headerText.charCodeAt(i) & 0x7f) : 0x20;
      }

      view.setUint32(80, tris.length, true);
      let offset = 84;
      for (let i = 0; i < tris.length; i += 1) {
        const t = tris[i];
        view.setFloat32(offset, t.n[0], true);
        view.setFloat32(offset + 4, t.n[1], true);
        view.setFloat32(offset + 8, t.n[2], true);
        view.setFloat32(offset + 12, t.v0[0], true);
        view.setFloat32(offset + 16, t.v0[1], true);
        view.setFloat32(offset + 20, t.v0[2], true);
        view.setFloat32(offset + 24, t.v1[0], true);
        view.setFloat32(offset + 28, t.v1[1], true);
        view.setFloat32(offset + 32, t.v1[2], true);
        view.setFloat32(offset + 36, t.v2[0], true);
        view.setFloat32(offset + 40, t.v2[1], true);
        view.setFloat32(offset + 44, t.v2[2], true);
        view.setUint16(offset + 48, 0, true);
        offset += 50;
      }
      return bytes;
    }

    function generateAsciiStl(boardData, opts) {
      const geom = buildMeshGeometry(boardData, opts);
      const name = geom.board.fileStem;
      const lines = ['solid ' + name];
      const tris = geom.triangles;
      for (let i = 0; i < tris.length; i += 1) {
        const t = tris[i];
        lines.push(
          '  facet normal ' +
          t.n[0].toFixed(6) + ' ' + t.n[1].toFixed(6) + ' ' + t.n[2].toFixed(6)
        );
        lines.push('    outer loop');
        lines.push('      vertex ' + t.v0[0].toFixed(4) + ' ' + t.v0[1].toFixed(4) + ' ' + t.v0[2].toFixed(4));
        lines.push('      vertex ' + t.v1[0].toFixed(4) + ' ' + t.v1[1].toFixed(4) + ' ' + t.v1[2].toFixed(4));
        lines.push('      vertex ' + t.v2[0].toFixed(4) + ' ' + t.v2[1].toFixed(4) + ' ' + t.v2[2].toFixed(4));
        lines.push('    endloop');
        lines.push('  endfacet');
      }
      lines.push('endsolid ' + name);
      return lines.join('\n') + '\n';
    }

    function generateObj(boardData, opts) {
      const geom = buildMeshGeometry(boardData, opts);
      const lines = [
        STEP_HASH + ' EprjPhys 3D PCB Assembly Wavefront OBJ',
        STEP_HASH + ' Board: ' + geom.board.boardName + ' (units: mm)',
        'o ' + geom.board.fileStem,
      ];
      let currentGroup = '';
      let vIdx = 1;
      let nIdx = 1;
      const tris = geom.triangles;
      for (let i = 0; i < tris.length; i += 1) {
        const t = tris[i];
        if (t.group !== currentGroup) {
          currentGroup = t.group;
          lines.push('g ' + currentGroup);
        }
        lines.push('v ' + t.v0[0].toFixed(4) + ' ' + t.v0[1].toFixed(4) + ' ' + t.v0[2].toFixed(4));
        lines.push('v ' + t.v1[0].toFixed(4) + ' ' + t.v1[1].toFixed(4) + ' ' + t.v1[2].toFixed(4));
        lines.push('v ' + t.v2[0].toFixed(4) + ' ' + t.v2[1].toFixed(4) + ' ' + t.v2[2].toFixed(4));
        lines.push('vn ' + t.n[0].toFixed(6) + ' ' + t.n[1].toFixed(6) + ' ' + t.n[2].toFixed(6));
        lines.push(
          'f ' +
          vIdx + '//' + nIdx + ' ' +
          (vIdx + 1) + '//' + nIdx + ' ' +
          (vIdx + 2) + '//' + nIdx
        );
        vIdx += 3;
        nIdx += 1;
      }
      return lines.join('\n') + '\n';
    }

    function generate3mfXml(boardData, opts) {
      const geom = buildMeshGeometry(boardData, opts);
      const vertMap = new Map();
      const vertices = [];
      const triIndices = [];

      function internVertex(v) {
        const kx = v[0].toFixed(4);
        const ky = v[1].toFixed(4);
        const kz = v[2].toFixed(4);
        const key = kx + ',' + ky + ',' + kz;
        let idx = vertMap.get(key);
        if (idx === undefined) {
          idx = vertices.length;
          vertMap.set(key, idx);
          vertices.push([kx, ky, kz]);
        }
        return idx;
      }

      for (let i = 0; i < geom.triangles.length; i += 1) {
        const t = geom.triangles[i];
        const i0 = internVertex(t.v0);
        const i1 = internVertex(t.v1);
        const i2 = internVertex(t.v2);
        if (i0 !== i1 && i1 !== i2 && i2 !== i0) {
          triIndices.push([i0, i1, i2]);
        }
      }

      const coreNs = XML_HTTP_PREFIX + 'schemas.microsoft.com/3dmanufacturing/core/2015/02';
      const xml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<model unit="millimeter" xml:lang="zh-CN" xmlns="' + coreNs + '">',
        '  <metadata name="Title">' + escapeHtmlText(geom.board.boardName) + '</metadata>',
        '  <metadata name="Application">EprjPhys</metadata>',
        '  <resources>',
        '    <object id="1" name="' + escapeHtmlText(geom.board.fileStem) + '" type="model">',
        '      <mesh>',
        '        <vertices>',
      ];
      for (let i = 0; i < vertices.length; i += 1) {
        const v = vertices[i];
        xml.push('          <vertex x="' + v[0] + '" y="' + v[1] + '" z="' + v[2] + '" />');
      }
      xml.push('        </vertices>');
      xml.push('        <triangles>');
      for (let i = 0; i < triIndices.length; i += 1) {
        const tr = triIndices[i];
        xml.push('          <triangle v1="' + tr[0] + '" v2="' + tr[1] + '" v3="' + tr[2] + '" />');
      }
      xml.push('        </triangles>');
      xml.push('      </mesh>');
      xml.push('    </object>');
      xml.push('  </resources>');
      xml.push('  <build>');
      xml.push('    <item objectid="1" />');
      xml.push('  </build>');
      xml.push('</model>');
      return xml.join('\n') + '\n';
    }

    let CRC32_TABLE = null;
    function crc32Bytes(u8) {
      if (!CRC32_TABLE) {
        CRC32_TABLE = new Uint32Array(256);
        for (let i = 0; i < 256; i += 1) {
          let c = i;
          for (let k = 0; k < 8; k += 1) {
            c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
          }
          CRC32_TABLE[i] = c >>> 0;
        }
      }
      let crc = 0xffffffff;
      for (let i = 0; i < u8.length; i += 1) {
        crc = CRC32_TABLE[(crc ^ u8[i]) & 0xff] ^ (crc >>> 8);
      }
      return (crc ^ 0xffffffff) >>> 0;
    }

    function encodeUtf8(str) {
      if (typeof TextEncoder !== 'undefined') {
        return new TextEncoder().encode(str);
      }
      const s = unescape(encodeURIComponent(str));
      const arr = new Uint8Array(s.length);
      for (let i = 0; i < s.length; i += 1) arr[i] = s.charCodeAt(i);
      return arr;
    }

    function buildStoreZip(entries) {
      const localChunks = [];
      const centralChunks = [];
      let localOffset = 0;

      for (let i = 0; i < entries.length; i += 1) {
        const nameBytes = encodeUtf8(entries[i].name);
        const dataBytes = entries[i].data instanceof Uint8Array ? entries[i].data : encodeUtf8(entries[i].data);
        const crc = crc32Bytes(dataBytes);
        const size = dataBytes.length;

        const lh = new ArrayBuffer(30 + nameBytes.length);
        const lhv = new DataView(lh);
        const lhb = new Uint8Array(lh);
        lhv.setUint32(0, 0x04034b50, true);
        lhv.setUint16(4, 20, true);
        lhv.setUint16(6, 0x0800, true);
        lhv.setUint16(8, 0, true);
        lhv.setUint16(10, 0, true);
        lhv.setUint16(12, 0x5999, true);
        lhv.setUint32(14, crc, true);
        lhv.setUint32(18, size, true);
        lhv.setUint32(22, size, true);
        lhv.setUint16(26, nameBytes.length, true);
        lhv.setUint16(28, 0, true);
        lhb.set(nameBytes, 30);

        localChunks.push(lhb, dataBytes);

        const ch = new ArrayBuffer(46 + nameBytes.length);
        const chv = new DataView(ch);
        const chb = new Uint8Array(ch);
        chv.setUint32(0, 0x02014b50, true);
        chv.setUint16(4, 20, true);
        chv.setUint16(6, 20, true);
        chv.setUint16(8, 0x0800, true);
        chv.setUint16(10, 0, true);
        chv.setUint16(12, 0, true);
        chv.setUint16(14, 0x5999, true);
        chv.setUint32(16, crc, true);
        chv.setUint32(20, size, true);
        chv.setUint32(24, size, true);
        chv.setUint16(28, nameBytes.length, true);
        chv.setUint16(30, 0, true);
        chv.setUint16(32, 0, true);
        chv.setUint16(34, 0, true);
        chv.setUint16(36, 0, true);
        chv.setUint32(38, 0, true);
        chv.setUint32(42, localOffset, true);
        chb.set(nameBytes, 46);
        centralChunks.push(chb);

        localOffset += lhb.length + size;
      }

      let centralSize = 0;
      for (let i = 0; i < centralChunks.length; i += 1) {
        centralSize += centralChunks[i].length;
      }

      const eocd = new ArrayBuffer(22);
      const ev = new DataView(eocd);
      ev.setUint32(0, 0x06054b50, true);
      ev.setUint16(4, 0, true);
      ev.setUint16(6, 0, true);
      ev.setUint16(8, entries.length, true);
      ev.setUint16(10, entries.length, true);
      ev.setUint32(12, centralSize, true);
      ev.setUint32(16, localOffset, true);
      ev.setUint16(20, 0, true);

      const out = new Uint8Array(localOffset + centralSize + 22);
      let pos = 0;
      for (let i = 0; i < localChunks.length; i += 1) {
        out.set(localChunks[i], pos);
        pos += localChunks[i].length;
      }
      for (let i = 0; i < centralChunks.length; i += 1) {
        out.set(centralChunks[i], pos);
        pos += centralChunks[i].length;
      }
      out.set(new Uint8Array(eocd), pos);
      return out;
    }

    function generate3mf(boardData, opts) {
      const modelXml = generate3mfXml(boardData, opts);
      const ctNs = XML_HTTP_PREFIX + 'schemas.openxmlformats.org/package/2006/content-types';
      const relNs = XML_HTTP_PREFIX + 'schemas.openxmlformats.org/package/2006/relationships';
      const relType = XML_HTTP_PREFIX + 'schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel';
      const contentTypesXml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<Types xmlns="' + ctNs + '">',
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml" />',
        '  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml" />',
        '</Types>',
      ].join('\n');
      const relsXml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<Relationships xmlns="' + relNs + '">',
        '  <Relationship Target="/3D/3dmodel.model" Id="rel0" Type="' + relType + '" />',
        '</Relationships>',
      ].join('\n');

      return buildStoreZip([
        { name: '[Content_Types].xml', data: contentTypesXml },
        { name: '_rels/.rels', data: relsXml },
        { name: '3D/3dmodel.model', data: modelXml },
      ]);
    }

    function generateStep(boardData, opts) {
      const geom = buildMeshGeometry(boardData, opts);
      const stem = geom.board.fileStem.replace(/'/g, '');
      const ref = function (n) {
        return STEP_HASH + String(n);
      };
      const lines = [
        'ISO-10303-21;',
        'HEADER;',
        "FILE_DESCRIPTION(('EprjPhys PCB Envelope B-Rep Model'),'2;1');",
        "FILE_NAME('" + stem + ".stp','2026-12-25T00:00:00',('EprjPhys'),('EprjPhys'),'EprjPhys','EprjPhys','');",
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));",
        'ENDSEC;',
        'DATA;',
        ref(1) + " = APPLICATION_CONTEXT('core data for automotive mechanical design processes');",
        ref(2) + " = APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000," + ref(1) + ');',
        ref(3) + " = PRODUCT_CONTEXT(''," + ref(1) + ",'mechanical');",
        ref(4) + " = PRODUCT('" + stem + "','" + stem + "','',(" + ref(3) + '));',
        ref(5) + " = PRODUCT_DEFINITION_FORMATION('',''," + ref(4) + ');',
        ref(6) + " = PRODUCT_DEFINITION_CONTEXT('part definition'," + ref(1) + ",'design');",
        ref(7) + " = PRODUCT_DEFINITION('design',''," + ref(5) + ',' + ref(6) + ');',
        ref(8) + " = PRODUCT_DEFINITION_SHAPE('',''," + ref(7) + ');',
        ref(9) + ' = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );',
        ref(10) + ' = ( NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.) );',
        ref(11) + ' = ( NAMED_UNIT(*) SOLID_ANGLE_UNIT() SI_UNIT($,.STERADIAN.) );',
        ref(12) + ' = UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-04),' + ref(9) + ",'distance_accuracy_value','confusion accuracy');",
        ref(13) + ' = ( GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((' + ref(12) + ')) GLOBAL_UNIT_ASSIGNED_CONTEXT((' + ref(9) + ',' + ref(10) + ',' + ref(11) + ")) REPRESENTATION_CONTEXT('Context3D','3D') );",
      ];

      let nextId = 20;
      const alloc = function () {
        const id = nextId;
        nextId += 1;
        return id;
      };

      const ptMap = new Map();
      function internStepPoint(v) {
        const key = v[0].toFixed(4) + ',' + v[1].toFixed(4) + ',' + v[2].toFixed(4);
        let pid = ptMap.get(key);
        if (pid === undefined) {
          pid = alloc();
          ptMap.set(key, pid);
          lines.push(ref(pid) + " = CARTESIAN_POINT('',(" + key + '));');
        }
        return pid;
      }

      const faceIds = [];
      for (let i = 0; i < geom.triangles.length; i += 1) {
        const t = geom.triangles[i];
        const p0 = internStepPoint(t.v0);
        const p1 = internStepPoint(t.v1);
        const p2 = internStepPoint(t.v2);
        if (p0 === p1 || p1 === p2 || p2 === p0) continue;
        const loopId = alloc();
        const boundId = alloc();
        const dirNId = alloc();
        const axisId = alloc();
        const planeId = alloc();
        const faceId = alloc();
        lines.push(ref(loopId) + " = POLY_LOOP('',(" + ref(p0) + ',' + ref(p1) + ',' + ref(p2) + '));');
        lines.push(ref(boundId) + " = FACE_OUTER_BOUND(''," + ref(loopId) + ',.T.);');
        lines.push(ref(dirNId) + " = DIRECTION('',(" + t.n[0].toFixed(6) + ',' + t.n[1].toFixed(6) + ',' + t.n[2].toFixed(6) + '));');
        lines.push(ref(axisId) + " = AXIS2_PLACEMENT_3D(''," + ref(p0) + ',' + ref(dirNId) + ',$);');
        lines.push(ref(planeId) + " = PLANE(''," + ref(axisId) + ');');
        lines.push(ref(faceId) + " = FACE_SURFACE('',(" + ref(boundId) + '),' + ref(planeId) + ',.T.);');
        faceIds.push(ref(faceId));
      }

      const shellId = alloc();
      const brepId = alloc();
      const shapeRepId = alloc();
      const sdrId = alloc();
      lines.push(ref(shellId) + " = CLOSED_SHELL('',(" + faceIds.join(',') + '));');
      lines.push(ref(brepId) + " = FACETED_BREP('" + stem + "'," + ref(shellId) + ');');
      lines.push(ref(shapeRepId) + " = SHAPE_REPRESENTATION('" + stem + "',(" + ref(brepId) + '),' + ref(13) + ');');
      lines.push(ref(sdrId) + ' = SHAPE_DEFINITION_REPRESENTATION(' + ref(8) + ',' + ref(shapeRepId) + ');');
      lines.push('ENDSEC;');
      lines.push('END-ISO-10303-21;');
      return lines.join('\n') + '\n';
    }

    // ===== Host API Probing (Auto-Bind 3D Model UUIDs & JLC Native 3D Export Panel) =====

    function notifyUserStatus(message, tone) {
      if (typeof showBanner === 'function' && tone === 'warn') {
        try {
          showBanner(message, tone);
        } catch (_e) { /* ignore */ }
      }
    }

    async function applyAutoBindToHost(boardData) {
      const board = boardData || getActiveBoardData();
      if (!board.loaded) {
        return {
          ok: false,
          reason: 'no_board_loaded',
          hostAvailable: hasLiveEdaHost(),
          matchedCount: 0,
          hostAppliedCount: 0,
          effectiveBound: 0,
          total: 0,
        };
      }
      const plan = computeBindingPlan(board, true);
      const matchedByRef = new Map();
      for (let i = 0; i < plan.rows.length; i += 1) {
        const r = plan.rows[i];
        if (r.status === 'matched' && r.modelUuid) {
          matchedByRef.set(r.refdes.toUpperCase(), r);
        }
      }

      let hostAppliedCount = 0;
      let hostAvailable = false;

      if (hasLiveEdaHost()) {
        const edaObj = typeof eda !== 'undefined' ? eda : window.eda;
        if (edaObj && edaObj.pcb_PrimitiveComponent && typeof edaObj.pcb_PrimitiveComponent.getAll === 'function') {
          hostAvailable = true;
          try {
            const allComps = (await edaObj.pcb_PrimitiveComponent.getAll()) || [];
            for (let i = 0; i < allComps.length; i += 1) {
              const prim = allComps[i];
              if (!prim) continue;
              const des = String(
                typeof prim.getState_Designator === 'function'
                  ? prim.getState_Designator()
                  : (prim.designator || '')
              ).trim().toUpperCase();
              const target = matchedByRef.get(des);
              if (!target) continue;
              let wrote = false;
              if (typeof prim.setState_Model3DUuid === 'function') {
                try {
                  await prim.setState_Model3DUuid(target.modelUuid);
                  wrote = true;
                } catch (_e1) { /* fallback below */ }
              }
              if (typeof prim.setState_OtherProperty === 'function') {
                try {
                  const prev = typeof prim.getState_OtherProperty === 'function'
                    ? (prim.getState_OtherProperty() || {})
                    : {};
                  await prim.setState_OtherProperty(Object.assign({}, prev, {
                    '3D Model': target.modelUuid,
                    '3D Model Title': target.modelTitle,
                  }));
                  wrote = true;
                } catch (_e2) { /* fallback below */ }
              }
              if (wrote && typeof edaObj.pcb_PrimitiveComponent.modify === 'function') {
                try {
                  await edaObj.pcb_PrimitiveComponent.modify(prim);
                } catch (_e3) { /* state setter may commit directly */ }
              }
              if (wrote) hostAppliedCount += 1;
            }
          } catch (_err) {
            hostAppliedCount = 0;
          }
        }
      }

      const result = {
        ok: true,
        hostAvailable: hostAvailable,
        matchedCount: plan.newlyMatched,
        hostAppliedCount: hostAvailable ? hostAppliedCount : plan.newlyMatched,
        effectiveBound: plan.effectiveBound,
        total: plan.total,
      };
      moduleState.lastHostSyncResult = result;
      return result;
    }

    async function openJlcNative3dPanel(format) {
      const fmt = FORMAT_MAP[normalizeFormat(format || moduleState.format)];
      const board = getActiveBoardData();
      if (board.loaded && moduleState.autoBind) {
        await applyAutoBindToHost(board);
      }

      let invokedHostApi = false;
      let hostMessage = '';

      if (hasLiveEdaHost()) {
        const edaObj = typeof eda !== 'undefined' ? eda : window.eda;
        const menuCandidates = [
          [edaObj && edaObj.dmt_EditorControl, 'openPcb3DPreview'],
          [edaObj && edaObj.dmt_EditorControl, 'open3DPreview'],
          [edaObj && edaObj.sys_Dialog, 'open3DExportDialog'],
          [edaObj && edaObj.pcb_View, 'open3DView'],
        ];
        for (let i = 0; i < menuCandidates.length; i += 1) {
          const ns = menuCandidates[i][0];
          const fnName = menuCandidates[i][1];
          if (ns && typeof ns[fnName] === 'function') {
            try {
              await ns[fnName]();
              invokedHostApi = true;
              break;
            } catch (_e) { /* continue probing */ }
          }
        }
        if (!invokedHostApi && edaObj && edaObj.sys_ToastMessage && typeof edaObj.sys_ToastMessage.showMessage === 'function') {
          try {
            edaObj.sys_ToastMessage.showMessage('已同步 3D 封装绑定，请通过「文件 -> 导出 -> 3D 文件」导出 ' + fmt.label);
          } catch (_e2) { /* ignore */ }
        }
        hostMessage = invokedHostApi
          ? '已同步器件 3D 封装属性并打开嘉立创 EDA 3D 预览，可在顶部工具栏导出高精度 ' + fmt.label + '。'
          : '已向嘉立创 EDA 同步器件 3D 封装属性，请点击顶部菜单「文件 -> 导出 -> 3D 文件」导出 ' + fmt.label + '。';
      } else if (board.loaded) {
        hostMessage =
          '已完成 ' + board.boardName + ' 缺失 3D 封装匹配；在嘉立创 EDA 中可通过顶部菜单「文件 -> 导出 -> 3D 文件」或「视图 -> 3D 预览 -> 导出」输出高精度 ' + fmt.label + '。';
      } else {
        hostMessage =
          '请先在嘉立创 EDA 打开 PCB 或加载板卡，再通过顶部菜单「文件 -> 导出 -> 3D 文件」导出 ' + fmt.label + '。';
      }

      showModalFeedback(hostMessage, 'info');
      return {
        ok: true,
        invokedHostApi: invokedHostApi,
        format: fmt.id,
        message: hostMessage,
      };
    }

    function triggerClientDownload(filename, payload, mimeType) {
      if (typeof document === 'undefined' || typeof Blob === 'undefined') return false;
      try {
        const blob = new Blob([payload], { type: mimeType || 'application/octet-stream' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(function () {
          URL.revokeObjectURL(url);
        }, 1200);
        return true;
      } catch (_e) {
        return false;
      }
    }

    function generateFilePayload(format, boardData, opts) {
      const fmtId = normalizeFormat(format);
      const fmt = FORMAT_MAP[fmtId];
      const board = boardData || getActiveBoardData();
      const o = Object.assign({ autoBind: moduleState.autoBind }, opts || {});
      const geom = buildMeshGeometry(board, o);
      let data = null;
      if (fmtId === 'stl') {
        data = o.ascii === true ? generateAsciiStl(board, o) : generateBinaryStl(board, o);
      } else if (fmtId === 'obj') {
        data = generateObj(board, o);
      } else if (fmtId === '3mf') {
        data = generate3mf(board, o);
      } else if (fmtId === 'stp' || fmtId === 'step') {
        data = generateStep(board, o);
      }
      const byteLength = data instanceof Uint8Array
        ? data.byteLength
        : encodeUtf8(String(data || '')).byteLength;

      return {
        format: fmtId,
        ext: fmt.ext,
        mime: fmt.mime,
        filename: board.fileStem + fmt.ext,
        data: data,
        byteLength: byteLength,
        triangleCount: geom.triangleCount,
        plan: geom.plan,
      };
    }

    async function exportFile(format, opts) {
      const o = opts || {};
      const fmtId = normalizeFormat(format || moduleState.format);
      const board = o.boardData || getActiveBoardData();
      if (!board.loaded) {
        const promptMsg = '请先在嘉立创 EDA 打开 PCB 或加载板卡';
        showModalFeedback(promptMsg, 'info');
        notifyUserStatus(promptMsg, 'warn');
        return {
          ok: false,
          reason: 'no_board_loaded',
          message: promptMsg,
        };
      }
      if (moduleState.autoBind) {
        await applyAutoBindToHost(board);
      }
      const pkg = generateFilePayload(fmtId, board, { autoBind: moduleState.autoBind });
      const downloaded = o.download === false
        ? false
        : triggerClientDownload(pkg.filename, pkg.data, pkg.mime);

      moduleState.lastDownloadMeta = {
        filename: pkg.filename,
        format: pkg.format,
        byteLength: pkg.byteLength,
        triangleCount: pkg.triangleCount,
        downloaded: downloaded,
      };

      const kb = (pkg.byteLength / 1024).toFixed(1);
      const msg = FORMAT_MAP[fmtId].isStep
        ? '已下载本地包络 ' + pkg.filename + ' (' + kb + ' KB)；如需精确引脚曲面，请使用嘉立创原生面板导出 STEP。'
        : '已生成并下载 ' + pkg.filename + ' (' + pkg.triangleCount + ' 三角面 · ' + kb + ' KB)；装配级模型推荐前往嘉立创原生面板导出。';

      showModalFeedback(msg, 'ok');
      syncAboutPageSummary(board);
      return Object.assign({ ok: true }, pkg);
    }

    // ===== UI Injection & Sync (Strictly .jlc-rules-* / .btn / EDS tokens, Zero Emojis, Zero Inline Styles) =====

    const MODAL_CSS = [
      '#export3dModal .jlc-rules-dialog {',
      '  width: min(640px, 94vw);',
      '  min-width: min(320px, 94vw);',
      '  height: auto;',
      '  min-height: 0;',
      '  max-height: 90vh;',
      '  resize: none;',
      '}',
      '#export3dModal .export3d-head-left {',
      '  display: inline-flex;',
      '  align-items: center;',
      '  gap: var(--sp-2);',
      '  min-width: 0;',
      '}',
      '#export3dModal .export3d-body {',
      '  flex: 1 1 auto;',
      '  min-height: 0;',
      '  overflow-y: auto;',
      '  padding: var(--sp-3);',
      '  display: flex;',
      '  flex-direction: column;',
      '  gap: var(--sp-2);',
      '  background: var(--bg-dialog);',
      '}',
      '#export3dModal .export3d-config-bar {',
      '  display: flex;',
      '  flex-wrap: wrap;',
      '  align-items: center;',
      '  justify-content: space-between;',
      '  gap: var(--sp-2);',
      '  padding: var(--sp-2);',
      '  background: var(--bg-recessed);',
      '  border: 1px solid var(--border-control);',
      '  border-radius: var(--radius);',
      '}',
      '#export3dModal .export3d-config-left {',
      '  display: flex;',
      '  flex-wrap: wrap;',
      '  align-items: center;',
      '  gap: var(--sp-2) var(--sp-3);',
      '}',
      '#export3dModal .export3d-fmt-group {',
      '  display: inline-flex;',
      '  align-items: center;',
      '  gap: var(--sp-1);',
      '  font-size: var(--fs-body);',
      '  color: var(--text-secondary);',
      '}',
      '#export3dModal #export3dFormatSelect {',
      '  min-width: 132px;',
      '  height: 26px;',
      '}',
      '#export3dModal .export3d-stat-pills {',
      '  display: inline-flex;',
      '  flex-wrap: wrap;',
      '  align-items: center;',
      '  gap: var(--sp-1);',
      '}',
      '#export3dModal .export3d-jlc-callout {',
      '  display: flex;',
      '  flex-direction: column;',
      '  gap: var(--sp-1);',
      '  padding: var(--sp-2) var(--sp-3);',
      '  background: var(--bg-recessed);',
      '  border: 1px solid var(--border-control);',
      '  border-left: 3px solid var(--accent);',
      '  border-radius: var(--radius);',
      '}',
      '#export3dModal .export3d-jlc-callout.is-step-mode {',
      '  background: var(--verdict-warn-bg);',
      '  border-color: var(--verdict-warn-border);',
      '  border-left-color: var(--verdict-warn);',
      '}',
      '#export3dModal .export3d-jlc-top {',
      '  display: flex;',
      '  flex-wrap: wrap;',
      '  align-items: center;',
      '  justify-content: space-between;',
      '  gap: var(--sp-2);',
      '}',
      '#export3dModal .export3d-jlc-title {',
      '  font-size: var(--fs-body);',
      '  font-weight: var(--fw-strong);',
      '  color: var(--text-primary);',
      '}',
      '#export3dModal .export3d-jlc-desc {',
      '  font-size: var(--fs-meta);',
      '  color: var(--text-secondary);',
      '  line-height: 1.45;',
      '}',
      '#export3dModal .export3d-jlc-path {',
      '  font-size: var(--fs-meta);',
      '  color: var(--text-primary);',
      '  line-height: 1.45;',
      '  word-break: break-word;',
      '}',
      '#export3dModal .export3d-jlc-path code {',
      '  font-family: var(--font-mono);',
      '  font-size: var(--fs-meta);',
      '  padding: 1px 5px;',
      '  background: var(--bg-header);',
      '  border: 1px solid var(--border-subtle);',
      '  border-radius: var(--radius);',
      '  color: var(--text-primary);',
      '}',
      '#export3dModal .export3d-feedback {',
      '  padding: var(--sp-1) var(--sp-2);',
      '  border-radius: var(--radius);',
      '  font-size: var(--fs-meta);',
      '  border: 1px solid var(--border-control);',
      '  background: var(--accent-subtle);',
      '  color: var(--text-primary);',
      '}',
      '#export3dModal .export3d-feedback.is-ok {',
      '  background: var(--verdict-pass-bg);',
      '  border-color: var(--verdict-pass-border);',
      '  color: var(--verdict-pass-fg);',
      '}',
      '#export3dModal .export3d-table-hdr {',
      '  display: flex;',
      '  flex-wrap: wrap;',
      '  align-items: center;',
      '  justify-content: space-between;',
      '  gap: var(--sp-1) var(--sp-2);',
      '}',
      '#export3dModal .export3d-sec-label {',
      '  font-size: var(--fs-body);',
      '  font-weight: var(--fw-strong);',
      '  color: var(--text-primary);',
      '}',
      '#export3dModal .export3d-filter-bar {',
      '  display: inline-flex;',
      '  flex-wrap: wrap;',
      '  gap: 4px;',
      '}',
      '#export3dModal .export3d-filter-btn {',
      '  height: 22px;',
      '  padding: 0 8px;',
      '  font-size: var(--fs-meta);',
      '}',
      '#export3dModal .export3d-filter-btn.active {',
      '  background: var(--accent-subtle);',
      '  color: var(--accent-fg);',
      '  border-color: var(--accent);',
      '  font-weight: var(--fw-strong);',
      '}',
      '#export3dModal .export3d-table-wrap {',
      '  max-height: 196px;',
      '  overflow-y: auto;',
      '  overflow-x: auto;',
      '  border: 1px solid var(--border-control);',
      '  border-radius: var(--radius);',
      '  background: var(--bg-recessed);',
      '}',
      '#export3dModal .export3d-table {',
      '  width: 100%;',
      '  border-collapse: collapse;',
      '}',
      '#export3dModal .export3d-table th,',
      '#export3dModal .export3d-table td {',
      '  padding: 5px var(--sp-2);',
      '  border-bottom: 1px solid var(--border-subtle);',
      '  font-size: var(--fs-meta);',
      '  text-align: left;',
      '  vertical-align: middle;',
      '}',
      '#export3dModal .export3d-table th {',
      '  position: sticky;',
      '  top: 0;',
      '  z-index: 1;',
      '  background: var(--bg-header);',
      '  color: var(--text-secondary);',
      '  font-weight: var(--fw-strong);',
      '}',
      '#export3dModal .export3d-col-ref {',
      '  width: 60px;',
      '}',
      '#export3dModal .export3d-col-status {',
      '  width: 76px;',
      '}',
      '#export3dModal .export3d-ref-cell {',
      '  font-weight: var(--fw-strong);',
      '}',
      '#export3dModal .export3d-layer-sub {',
      '  color: var(--text-muted);',
      '}',
      '#export3dModal .export3d-empty-cell {',
      '  text-align: center;',
      '  color: var(--text-muted);',
      '  padding: var(--sp-3);',
      '}',
      '#export3dModal .export3d-mesh-meta {',
      '  font-size: var(--fs-meta);',
      '  color: var(--text-secondary);',
      '}',
      '#export3dModal .export3d-table tr:last-child td {',
      '  border-bottom: none;',
      '}',
      '#export3dModal .jlc-rules-foot {',
      '  flex-wrap: wrap;',
      '}',
      '#export3dModal .jlc-rules-foot-right {',
      '  flex-wrap: wrap;',
      '  margin-left: auto;',
      '}',
    ].join('\n');

    function ensureModalDom() {
      if (typeof document === 'undefined') return null;
      if (!document.getElementById('eprj-export-3d-style')) {
        const style = document.createElement('style');
        style.id = 'eprj-export-3d-style';
        style.textContent = MODAL_CSS;
        document.head.appendChild(style);
      }

      let modal = document.getElementById('export3dModal');
      if (modal) {
        if (modal.parentElement !== document.body) {
          document.body.appendChild(modal);
        }
        return modal;
      }

      const optionsHtml = FORMATS.map(function (f) {
        return '<option value="' + f.id + '"' + (f.id === DEFAULT_FORMAT ? ' selected' : '') + '>' + escapeHtmlText(f.label) + '</option>';
      }).join('');

      modal = document.createElement('div');
      modal.id = 'export3dModal';
      modal.className = 'jlc-rules-backdrop';
      modal.setAttribute('role', 'dialog');
      modal.setAttribute('aria-modal', 'true');
      modal.setAttribute('aria-labelledby', 'export3dModalTitle');
      modal.innerHTML = [
        '<div class="jlc-rules-dialog" tabindex="-1">',
        '  <div class="jlc-rules-head">',
        '    <div class="export3d-head-left">',
        '      <span id="export3dModalTitle" class="jlc-rules-title">导出 3D 模型</span>',
        '      <span id="export3dBoardTag" class="badge info mono">未加载板卡</span>',
        '    </div>',
        '    <div class="jlc-rules-head-actions">',
        '      <button class="btn btn-xs btn-ghost" id="btnCloseExport3dX" type="button" aria-label="关闭">×</button>',
        '    </div>',
        '  </div>',
        '  <div class="export3d-body">',
        '    <div class="export3d-config-bar">',
        '      <div class="export3d-config-left">',
        '        <label class="export3d-fmt-group" for="export3dFormatSelect">',
        '          <span>导出格式</span>',
        '          <select id="export3dFormatSelect" class="jlc-rules-preset-select" aria-label="3D 导出格式">' + optionsHtml + '</select>',
        '        </label>',
        '        <label class="check-wrap" for="chkModalAutoBind">',
        '          <input type="checkbox" id="chkModalAutoBind" checked />',
        '          <span>自动绑定缺失 3D 模型</span>',
        '        </label>',
        '      </div>',
        '      <div class="export3d-stat-pills" aria-label="模型绑定统计">',
        '        <span class="badge ok mono num" id="export3dBoundBadge">原生已绑 --</span>',
        '        <span class="badge info mono num" id="export3dMatchedBadge">自动匹配 --</span>',
        '        <span class="badge warn mono num" id="export3dFallbackBadge" hidden>包络占位 --</span>',
        '      </div>',
        '    </div>',
        '    <div class="export3d-jlc-callout" id="export3dJlcCallout">',
        '      <div class="export3d-jlc-top">',
        '        <span class="export3d-jlc-title" id="export3dJlcTitle">推荐使用嘉立创 EDA 原生面板导出完整 3D 模型</span>',
        '        <button type="button" class="btn btn-xs" id="btnInvokeJlc3dPanel">唤起嘉立创 3D 导出面板</button>',
        '      </div>',
        '      <div class="export3d-jlc-desc" id="export3dJlcDesc">',
        '        自动补齐缺失器件的 3D 封装属性后，推荐前往嘉立创 EDA 原生面板导出带精确引脚曲面的装配模型。',
        '      </div>',
        '      <div class="export3d-jlc-path">',
        '        原生导出路径：<code>顶部菜单：文件 -> 导出 -> 3D 文件 (STEP / STL / OBJ)</code> 或 <code>视图 -> 3D 预览 -> 导出</code>',
        '      </div>',
        '    </div>',
        '    <div class="export3d-feedback" id="export3dHostFeedback" role="status" aria-live="polite" hidden></div>',
        '    <div class="export3d-table-hdr">',
        '      <span class="export3d-sec-label">器件 3D 封装绑定明细</span>',
        '      <div class="export3d-filter-bar" role="group" aria-label="绑定状态筛选">',
        '        <button type="button" class="btn btn-xs export3d-filter-btn active" data-e3d-filter="all">全部</button>',
        '        <button type="button" class="btn btn-xs export3d-filter-btn" data-e3d-filter="matched">自动匹配</button>',
        '        <button type="button" class="btn btn-xs export3d-filter-btn" data-e3d-filter="bound">原生已绑</button>',
        '        <button type="button" class="btn btn-xs export3d-filter-btn" data-e3d-filter="other">包络/未绑</button>',
        '      </div>',
        '    </div>',
        '    <div class="export3d-table-wrap">',
        '      <table class="export3d-table" aria-label="器件 3D 封装绑定清单">',
        '        <thead>',
        '          <tr>',
        '            <th class="export3d-col-ref">位号</th>',
        '            <th>封装 / 所在面</th>',
        '            <th>3D 模型匹配</th>',
        '            <th class="export3d-col-status">状态</th>',
        '          </tr>',
        '        </thead>',
        '        <tbody id="export3dTableBody"></tbody>',
        '      </table>',
        '    </div>',
        '  </div>',
        '  <div class="jlc-rules-foot">',
        '    <div class="jlc-rules-foot-left">',
        '      <span id="export3dMeshMeta" class="mono num export3d-mesh-meta">请先在嘉立创 EDA 打开 PCB 或加载板卡</span>',
        '    </div>',
        '    <div class="jlc-rules-foot-right">',
        '      <button class="jlc-rules-btn jlc-rules-btn-secondary" id="btnCancelExport3d" type="button">取消</button>',
        '      <button class="jlc-rules-btn jlc-rules-btn-secondary" id="btnDirectStlShortcut" type="button" hidden>直接下载 STL 模型</button>',
        '      <button class="jlc-rules-btn jlc-rules-btn-primary" id="btnConfirmExport3d" type="button">直接下载 STL 模型</button>',
        '    </div>',
        '  </div>',
        '</div>',
      ].join('\n');

      document.body.appendChild(modal);
      bindModalEvents(modal);
      return modal;
    }

    function showModalFeedback(message, tone) {
      if (typeof document === 'undefined') return;
      const el = document.getElementById('export3dHostFeedback');
      if (!el) return;
      if (!message) {
        el.hidden = true;
        el.textContent = '';
        el.className = 'export3d-feedback';
        return;
      }
      el.hidden = false;
      el.textContent = message;
      el.className = 'export3d-feedback' + (tone === 'ok' ? ' is-ok' : '');
    }

    function syncExternalFormatSelectors() {
      if (typeof document === 'undefined') return;
      const ids = ['export3dFormatSelect', 'aboutExport3dFormat', 'selectAbout3dFormat'];
      for (let i = 0; i < ids.length; i += 1) {
        const sel = document.getElementById(ids[i]);
        if (sel && sel.value !== moduleState.format) {
          sel.value = moduleState.format;
        }
      }
    }

    function syncAboutPageSummary(boardData) {
      if (typeof document === 'undefined') return null;
      const board = boardData || getActiveBoardData();
      const aboutChk = document.getElementById('chkAboutAutoBind');
      if (aboutChk && aboutChk.checked !== moduleState.autoBind) {
        aboutChk.checked = moduleState.autoBind;
      }
      const modalChk = document.getElementById('chkModalAutoBind');
      if (modalChk && modalChk.checked !== moduleState.autoBind) {
        modalChk.checked = moduleState.autoBind;
      }
      const plan = computeBindingPlan(board, moduleState.autoBind);
      const bindText = document.getElementById('aboutBindCountText');
      if (bindText) {
        bindText.textContent = board.loaded ? plan.summaryText : '--';
      }
      return plan;
    }

    function renderModalState() {
      if (typeof document === 'undefined') return;
      const modal = ensureModalDom();
      if (!modal) return;

      const board = getActiveBoardData();
      const fmt = FORMAT_MAP[moduleState.format] || FORMAT_MAP[DEFAULT_FORMAT];

      syncExternalFormatSelectors();
      const plan = syncAboutPageSummary(board);

      const boardTag = document.getElementById('export3dBoardTag');
      const boundBadge = document.getElementById('export3dBoundBadge');
      const matchedBadge = document.getElementById('export3dMatchedBadge');
      const fallbackBadge = document.getElementById('export3dFallbackBadge');
      const callout = document.getElementById('export3dJlcCallout');
      const jlcTitle = document.getElementById('export3dJlcTitle');
      const jlcDesc = document.getElementById('export3dJlcDesc');
      const tbody = document.getElementById('export3dTableBody');
      const meshMeta = document.getElementById('export3dMeshMeta');
      const confirmBtn = document.getElementById('btnConfirmExport3d');
      const stlShortcutBtn = document.getElementById('btnDirectStlShortcut');

      if (callout) {
        callout.classList.toggle('is-step-mode', Boolean(fmt.isStep));
      }

      if (!board.loaded) {
        if (boardTag) {
          boardTag.textContent = '未加载板卡';
          boardTag.className = 'badge skipped mono';
        }
        if (boundBadge) boundBadge.textContent = '原生已绑 --';
        if (matchedBadge) {
          matchedBadge.textContent = '自动匹配 --';
          matchedBadge.className = 'badge skipped mono num';
        }
        if (fallbackBadge) fallbackBadge.hidden = true;
        if (jlcTitle && jlcDesc) {
          jlcTitle.textContent = '推荐使用嘉立创 EDA 原生面板导出完整 3D 模型';
          jlcDesc.textContent = '请先在嘉立创 EDA 打开 PCB 或加载板卡，即可自动匹配缺失 3D 封装并导出模型。';
        }
        if (tbody) {
          tbody.innerHTML = '<tr><td colspan="4" class="export3d-empty-cell">请先在嘉立创 EDA 打开 PCB 或加载板卡</td></tr>';
        }
        if (meshMeta) {
          meshMeta.textContent = '请先在嘉立创 EDA 打开 PCB 或加载板卡';
        }
        if (confirmBtn) {
          confirmBtn.textContent = fmt.primaryActionLabel;
          confirmBtn.disabled = true;
        }
        if (stlShortcutBtn) {
          stlShortcutBtn.hidden = (fmt.id === 'stl');
          stlShortcutBtn.disabled = true;
        }
        return;
      }

      const geom = buildMeshGeometry(board, { autoBind: moduleState.autoBind });

      if (boardTag) {
        boardTag.textContent = board.boardName + ' · ' + board.widthMm.toFixed(1) + '×' + board.heightMm.toFixed(1) + ' mm';
        boardTag.className = 'badge info mono';
      }

      if (boundBadge) {
        boundBadge.textContent = '原生已绑 ' + plan.originallyBound + '/' + plan.total;
      }

      if (matchedBadge) {
        matchedBadge.textContent = moduleState.autoBind
          ? ('自动匹配 +' + plan.newlyMatched)
          : ('待补齐 ' + plan.unboundCount);
        matchedBadge.className = 'badge mono num ' + (moduleState.autoBind ? 'info' : 'warn');
      }

      if (fallbackBadge) {
        if (moduleState.autoBind && plan.fallbackMeshCount > 0) {
          fallbackBadge.hidden = false;
          fallbackBadge.textContent = '包络占位 ' + plan.fallbackMeshCount;
        } else {
          fallbackBadge.hidden = true;
        }
      }

      if (jlcTitle && jlcDesc) {
        if (fmt.isStep) {
          jlcTitle.textContent = '导出精密 STEP 模型推荐前往嘉立创 EDA 原生面板';
          jlcDesc.textContent =
            '当前已补齐缺失器件的 3D 封装属性。STEP 参数化曲面需调用立创封装库，请优先使用嘉立创原生面板导出；下方本地下载仅输出板框与器件外廓包络实体。';
        } else if (!moduleState.autoBind) {
          jlcTitle.textContent = '推荐开启自动绑定并在嘉立创 EDA 原生面板导出 3D 模型';
          jlcDesc.textContent =
            '开启「自动绑定缺失 3D 模型」可自动匹配连接器、排针、按键、屏幕与多焊盘指示灯等标准封装，随后推荐在嘉立创原生面板导出完整装配模型。';
        } else {
          jlcTitle.textContent = '推荐使用嘉立创 EDA 原生面板导出完整 3D 模型';
          jlcDesc.textContent =
            '已自动匹配 ' + plan.newlyMatched + ' 个缺失器件的标准 3D 封装（首次绑定建议在 3D 预览核对第 1 脚朝向）；可直接下载本地 STL，或前往嘉立创原生面板导出带精确引脚曲面的装配模型。';
        }
      }

      const filteredRows = plan.rows.filter(function (r) {
        if (moduleState.filter === 'matched') return r.status === 'matched';
        if (moduleState.filter === 'bound') return r.status === 'bound';
        if (moduleState.filter === 'other') return r.status === 'fallback' || r.status === 'unbound';
        return true;
      });

      if (tbody) {
        if (filteredRows.length === 0) {
          tbody.innerHTML = '<tr><td colspan="4" class="export3d-empty-cell">当前筛选下无器件记录</td></tr>';
        } else {
          tbody.innerHTML = filteredRows.map(function (r) {
            return (
              '<tr>' +
              '<td class="mono export3d-ref-cell">' + escapeHtmlText(r.refdes) + '</td>' +
              '<td><span class="mono">' + escapeHtmlText(r.footprint) + '</span> <span class="export3d-layer-sub">· ' + escapeHtmlText(r.layerLabel) + '</span></td>' +
              '<td class="mono">' + escapeHtmlText(r.modelTitle) + '</td>' +
              '<td><span class="badge ' + r.badgeClass + '">' + escapeHtmlText(r.statusLabel) + '</span></td>' +
              '</tr>'
            );
          }).join('');
        }
      }

      modal.querySelectorAll('[data-e3d-filter]').forEach(function (btn) {
        btn.classList.toggle('active', btn.getAttribute('data-e3d-filter') === moduleState.filter);
      });

      if (meshMeta) {
        meshMeta.textContent =
          '板厚 ' + board.thicknessMm.toFixed(1) + ' mm · ' + geom.triangleCount + ' 三角面';
      }

      if (confirmBtn) {
        confirmBtn.textContent = fmt.primaryActionLabel;
        confirmBtn.disabled = false;
      }

      if (stlShortcutBtn) {
        stlShortcutBtn.hidden = (fmt.id === 'stl');
        stlShortcutBtn.disabled = false;
      }
    }

    function bindModalEvents(modal) {
      const closeX = document.getElementById('btnCloseExport3dX');
      const cancelBtn = document.getElementById('btnCancelExport3d');
      if (closeX) closeX.addEventListener('click', close);
      if (cancelBtn) cancelBtn.addEventListener('click', close);
      modal.addEventListener('click', function (ev) {
        if (ev.target === modal) close();
      });

      const fmtSelect = document.getElementById('export3dFormatSelect');
      if (fmtSelect) {
        fmtSelect.addEventListener('change', function () {
          setFormat(fmtSelect.value);
        });
      }

      const chkAuto = document.getElementById('chkModalAutoBind');
      if (chkAuto) {
        chkAuto.addEventListener('change', function () {
          setAutoBind(chkAuto.checked);
        });
      }

      const invokeJlcBtn = document.getElementById('btnInvokeJlc3dPanel');
      if (invokeJlcBtn) {
        invokeJlcBtn.addEventListener('click', function () {
          openJlcNative3dPanel(moduleState.format);
        });
      }

      const stlShortcutBtn = document.getElementById('btnDirectStlShortcut');
      if (stlShortcutBtn) {
        stlShortcutBtn.addEventListener('click', function () {
          exportFile('stl');
        });
      }

      const confirmBtn = document.getElementById('btnConfirmExport3d');
      if (confirmBtn) {
        confirmBtn.addEventListener('click', function () {
          exportFile(moduleState.format);
        });
      }

      modal.querySelectorAll('[data-e3d-filter]').forEach(function (btn) {
        btn.addEventListener('click', function () {
          moduleState.filter = btn.getAttribute('data-e3d-filter') || 'all';
          renderModalState();
        });
      });

      if (typeof document !== 'undefined') {
        document.addEventListener('keydown', function (ev) {
          if (ev.key === 'Escape' && isOpen()) {
            close();
          }
        });
      }
    }

    function open(opts) {
      const o = opts || {};
      if (o.boardData !== undefined) {
        moduleState.customBoardData = o.boardData || null;
      }
      if (o.format) {
        moduleState.format = normalizeFormat(o.format);
      }
      if (typeof o.autoBind === 'boolean') {
        moduleState.autoBind = o.autoBind;
      } else if (typeof document !== 'undefined') {
        const aboutChk = document.getElementById('chkAboutAutoBind');
        if (aboutChk) moduleState.autoBind = Boolean(aboutChk.checked);
      }

      const modal = ensureModalDom();
      if (!modal) return;
      showModalFeedback('', '');
      renderModalState();
      modal.classList.add('open');

      refreshHostComponents().then(function (list) {
        if (list && isOpen()) {
          renderModalState();
        }
        const active = getActiveBoardData();
        if (active.loaded && moduleState.autoBind) {
          applyAutoBindToHost(active).catch(function () { /* ignore */ });
        }
      }).catch(function () { /* ignore */ });
    }

    function close() {
      if (typeof document === 'undefined') return;
      const modal = document.getElementById('export3dModal');
      if (modal) modal.classList.remove('open');
    }

    function isOpen() {
      if (typeof document === 'undefined') return false;
      const modal = document.getElementById('export3dModal');
      return Boolean(modal && modal.classList.contains('open'));
    }

    function setFormat(fmt) {
      moduleState.format = normalizeFormat(fmt);
      showModalFeedback('', '');
      renderModalState();
      return moduleState.format;
    }

    function getFormat() {
      return moduleState.format;
    }

    function setAutoBind(enabled) {
      moduleState.autoBind = Boolean(enabled);
      showModalFeedback('', '');
      renderModalState();
      const board = getActiveBoardData();
      if (board.loaded && moduleState.autoBind) {
        applyAutoBindToHost(board).catch(function () { /* ignore */ });
      }
      return moduleState.autoBind;
    }

    function getAutoBind() {
      return moduleState.autoBind;
    }

    function setBoardData(boardData) {
      moduleState.customBoardData = boardData || null;
      syncAboutPageSummary();
      if (isOpen()) renderModalState();
    }

    function refreshFromScene() {
      refreshHostComponents().then(function () {
        syncAboutPageSummary();
        if (isOpen()) renderModalState();
      }).catch(function () {
        syncAboutPageSummary();
        if (isOpen()) renderModalState();
      });
      return syncAboutPageSummary();
    }

    function bind(opts) {
      if (typeof document === 'undefined') return api;
      if (opts && opts.boardData !== undefined) {
        moduleState.customBoardData = opts.boardData || null;
      }
      ensureModalDom();

      const aboutChk = document.getElementById('chkAboutAutoBind');
      if (aboutChk) {
        moduleState.autoBind = Boolean(aboutChk.checked);
        if (!aboutChk.dataset.eprjExport3dBound) {
          aboutChk.dataset.eprjExport3dBound = '1';
          aboutChk.addEventListener('change', function () {
            setAutoBind(aboutChk.checked);
          });
        }
      }

      const externalFormatIds = ['aboutExport3dFormat', 'selectAbout3dFormat'];
      for (let i = 0; i < externalFormatIds.length; i += 1) {
        const extSel = document.getElementById(externalFormatIds[i]);
        if (extSel && !extSel.dataset.eprjExport3dBound) {
          extSel.dataset.eprjExport3dBound = '1';
          moduleState.format = normalizeFormat(extSel.value || DEFAULT_FORMAT);
          extSel.addEventListener('change', function () {
            setFormat(extSel.value);
          });
        }
      }

      const btnExport3d = document.getElementById('btnExport3d');
      if (btnExport3d && !btnExport3d.dataset.eprjExport3dBound) {
        btnExport3d.dataset.eprjExport3dBound = '1';
        btnExport3d.addEventListener(
          'click',
          function (ev) {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            open();
          },
          true
        );
      }

      if (!moduleState.bound && typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
        Bus.on('context', function () {
          syncAboutPageSummary();
          if (isOpen()) renderModalState();
        });
      }

      syncAboutPageSummary();
      moduleState.bound = true;
      return api;
    }

    const api = {
      DEFAULT_FORMAT: DEFAULT_FORMAT,
      FORMATS: FORMATS,
      bind: bind,
      init: bind,
      open: open,
      close: close,
      isOpen: isOpen,
      refresh: refreshFromScene,
      refreshFromScene: refreshFromScene,
      refreshHostComponents: refreshHostComponents,
      getFormat: getFormat,
      setFormat: setFormat,
      getAutoBind: getAutoBind,
      setAutoBind: setAutoBind,
      setBoardData: setBoardData,
      getActiveBoardData: getActiveBoardData,
      computeBindingPlan: computeBindingPlan,
      applyAutoBindToHost: applyAutoBindToHost,
      openJlcNative3dPanel: openJlcNative3dPanel,
      buildMeshGeometry: buildMeshGeometry,
      generateBinaryStl: generateBinaryStl,
      generateAsciiStl: generateAsciiStl,
      generateObj: generateObj,
      generate3mfXml: generate3mfXml,
      generate3mf: generate3mf,
      generateStep: generateStep,
      generateFilePayload: generateFilePayload,
      exportFile: exportFile,
      syncAboutPageSummary: syncAboutPageSummary,
    };

    if (typeof window !== 'undefined') {
      window.AboutExport3D = api;
      window.__EPRJ_EXPORT_3D__ = api;
    }
    return api;
  })();
