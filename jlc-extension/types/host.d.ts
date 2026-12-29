// JLCEDA Pro APIs consumed by the classic scripts. Some older hosts return
// primitive IDs or false instead of proxy objects, or omit optional APIs.
interface EdaDocument {
  uuid: string;
  name?: string;
  title?: string;
  friendlyName?: string;
  parentProjectUuid?: string;
  projectUuid?: string;
  documentUuid?: string;
  pageUuid?: string;
  id?: string;
  tabId?: string;
  docType?: string | number;
  documentType?: string | number;
}

interface EdaPrimitive {
  primitiveId?: string;
  id?: string;
  uuid?: string;
  net?: string;
  getState_PrimitiveId?(): string;
  getState_Net?(): string;
  getState_Designator?(): string;
  getState_X?(): number;
  getState_Y?(): number;
}
interface EdaComponent extends EdaPrimitive {
  designator?: string;
  name?: string;
  layer?: number;
  x?: number;
  y?: number;
  rotation?: number;
  model3dTitle?: string;
  model3dUuid?: string;
  model3dTransform?: string;
  pads?: unknown[];
  getState_Pads?(): unknown[];
  value?: string;
  footprintName?: string;
  footprint?: string;
  otherProperty?: Record<string, string>;
  getState_Layer?(): number;
  getState_Name?(): string;
  getState_Rotation?(): number;
  getState_FootprintName?(): string;
  getState_Footprint?(): { libraryUuid: string; uuid: string; name?: string } | undefined;
  getState_Model3D?(): { libraryUuid: string; uuid: string; name?: string } | undefined;
  getState_Model3DUuid?(): string;
  getState_OtherProperty?(): Record<string, string>;
}
interface EdaPin extends EdaPrimitive {
  pinNumber?: string;
  number?: string;
  pin?: string;
  pinName?: string;
  name?: string;
  electricalType?: string;
  electric?: string;
  getState_PinNumber?(): string;
  getState_PinName?(): string;
  getState_ElectricalType?(): string;
}
interface EdaDrcItem {
  rule?: string;
  ruleName?: string;
  type?: string;
  net?: string;
  netName?: string;
  layer?: string | number;
  description?: string;
  message?: string;
}
interface EdaDrcReport {
  ok?: boolean;
  complete?: boolean;
  drcComplete?: boolean;
  incomplete?: boolean;
  drcIncomplete?: boolean;
  cancelled?: boolean;
  error?: unknown;
  truncated?: boolean;
  hasMore?: boolean;
  errors?: EdaDrcItem[];
  warnings?: EdaDrcItem[];
  violations?: EdaDrcItem[];
  items?: EdaDrcItem[];
  list?: EdaDrcItem[];
  totalCount?: number;
  state?: string;
  failedItems?: number;
}
interface EdaRatlinesPage {
  items?: object[];
  data?: object[];
  ratlines?: object[];
  list?: object[];
  total?: number;
  nextCursor?: string;
  next_cursor?: string;
  cursor?: string;
  hasMore?: boolean;
  has_more?: boolean;
}
interface EdaModelExport {
  obj_zip_base64?: string;
  fileBase64?: string;
  base64?: string;
  objText?: string;
  text?: string;
  arrayBuffer?(): Promise<ArrayBuffer>;
}
interface EdaCollection<T extends EdaPrimitive = EdaPrimitive> {
  getAll(net?: string, layer?: number): Promise<T[]>;
}
interface EdaRemovable {
  delete(id: string | string[]): Promise<boolean>;
}
type EdaCreated = Promise<EdaPrimitive | string | false | null | undefined>;
type EdaPolygon = { getSource?(): (number | string)[] } | number[][];
type EdaListener = (id: string, kind: string, listener: (type: string) => void, once: boolean) => void | Promise<boolean>;
interface EdaDialog {
  showInformationMessage(content: string, title?: string): undefined | Promise<void>;
}
type EdaUserInfo = Partial<Record<
  'customerCode' | 'customer_code' | 'userCode' | 'user_code' | 'code' | 'uid' |
  'username' | 'userName' | 'nickname' | 'name', string | number>>;
interface EdaUserApi {
  getCustomerCode?(): Promise<string | number>;
  getUserCode?(): Promise<string | number>;
  getUserInfo?(): Promise<EdaUserInfo>;
  getCurrentUser?(): Promise<EdaUserInfo>;
  getAccountInfo?(): Promise<EdaUserInfo>;
  getUserName?(): Promise<string>;
}
interface EdaHost {
  version?: string;
  sys_Window: {
    getCurrentTheme(): Promise<string> | string;
    open(url: string, target?: string): void | Promise<boolean>;
  };
  sys_IFrame: {
    showIFrame(id: string): Promise<boolean>;
    closeIFrame(id: string): Promise<boolean>;
    hideIFrame(id: string): Promise<boolean>;
    openIFrame(url: string, width: number, height: number, id: string, options: {
      title: string; grayscaleMask: boolean; maximizeButton: boolean; minimizeButton: boolean;
      resizable: boolean; buttonCallbackFn(button: string): void; onBeforeCloseCallFn(): void;
    }): Promise<boolean>;
  };
  sys_Message: { showToastMessage(text: string, type?: string, seconds?: number): undefined | Promise<void> };
  sys_MessageBox?: EdaDialog;
  sys_Dialog?: EdaDialog;
  sys_ToastMessage?: { showMessage(message: string): void };
  sys_MessageBus: {
    publish(topic: string, message: string): void;
    subscribe(topic: string, callback: (message: unknown) => void): { cancel(): void };
  };
  sys_ClientUrl: {
    request(url: string, method: string, body?: BodyInit, options?: {headers?: HeadersInit; redirect?: RequestRedirect}): Promise<Response>;
  };
  sys_Environment: EdaUserApi & { getVersion(): Promise<string>; isOfflineMode(): boolean | Promise<boolean> };
  sys_ClientSystem?: EdaUserApi;
  sys_Account?: EdaUserApi;
  sys_User?: EdaUserApi;
  dmt_User?: EdaUserApi;
  sys_Storage: {
    getExtensionUserConfig(key: string): unknown;
    setExtensionUserConfig(key: string, data: string): Promise<boolean>;
  };
  sys_FileSystem: {
    getExtensionFile(path: string): Promise<File | undefined>;
    saveFile(file: Blob, name?: string): Promise<void>;
  };
  sys_FileManager: {
    getDocumentFile(name?: string, password?: string, format?: 'epro' | 'epro2'): Promise<File | undefined>;
    getDocumentSource(): Promise<string | undefined>;
    setDocumentSource(source: string): Promise<boolean>;
    getSchematicFile?(name?: string, password?: string, format?: 'esch2'): Promise<File | undefined>;
    getProjectFile?(name?: string, password?: string, format?: 'epro2'): Promise<File | undefined>;
    getProjectFileByProjectUuid?(uuid: string, name?: string): Promise<File | undefined>;
  };
  dmt_Pcb: { getCurrentPcbInfo(): Promise<EdaDocument | undefined> };
  dmt_Project: { getCurrentProjectInfo(): Promise<EdaDocument | undefined> };
  dmt_SelectControl: { getCurrentDocumentInfo(): Promise<EdaDocument | undefined> };
  dmt_EditorControl: {
    openDocument(uuid: string): Promise<string | undefined>;
    activateDocument(tabId: string): Promise<boolean>;
    waitForDocumentReady(tabId: string): Promise<boolean>;
    zoomToRegion(x1: number, y1: number, x2: number, y2: number): Promise<boolean>;
    zoomTo(x: number, y: number, scale: number): Promise<boolean>;
    generateIndicatorMarkers(points: {x: number; y: number}[]): Promise<boolean>;
    generateIndicatorMarkers(x: number, y: number): Promise<boolean>;
    removeIndicatorMarkers(): Promise<boolean>;
  };
  dmt_Schematic: {
    getAllSchematicsInfo(): Promise<{pages?: EdaDocument[]; schematicPages?: EdaDocument[]}[]>;
    getAllSchematicPagesInfo(): Promise<EdaDocument[]>;
    getCurrentSchematicAllSchematicPagesInfo(): Promise<EdaDocument[]>;
  };
  sch_PrimitiveComponent: {
    getAll(type?: string, allPages?: boolean): Promise<EdaComponent[]>;
    getAllPinsByPrimitiveId(id: string): Promise<EdaPin[]>;
  };
  sch_PrimitiveWire: { getAll(): Promise<EdaPrimitive[]> };
  sch_Netlist: { getNetlist(format?: string): Promise<string | object> };
  sch_ManufactureData: { getNetlistFile(name?: string, format?: string): Promise<File | undefined> };
  pcb_PrimitiveComponent: EdaCollection<EdaComponent>;
  pcb_PrimitivePad: EdaCollection;
  pcb_PrimitiveLine: EdaCollection & EdaRemovable & {
    create(net: string, layer: number, sx: number, sy: number, ex: number, ey: number, width: number, lock?: boolean): EdaCreated;
    modify(id: string, attrs: Partial<Record<'startX' | 'startY' | 'endX' | 'endY' | 'lineWidth', number>>): Promise<EdaPrimitive | boolean>;
    get(id: string): Promise<EdaPrimitive | undefined>;
  };
  pcb_PrimitiveArc: EdaCollection & EdaRemovable & {
    create(net: string, layer: number, sx: number, sy: number, ex: number, ey: number, angle: number, width: number, mode: number, lock?: boolean): EdaCreated;
  };
  pcb_PrimitiveVia: EdaCollection & EdaRemovable & {
    create(net: string, x: number, y: number, hole: number, diameter: number, type?: string | number, top?: number, bottom?: number, lock?: boolean): EdaCreated;
    modify(id: string, attrs: {x?: number; y?: number}): Promise<EdaPrimitive | boolean>;
  };
  EPCB_PrimitiveFillMode?: { SOLID: number };
  pcb_PrimitiveFill: EdaRemovable & {
    create(layer: number, polygon: EdaPolygon, net: string, mode: number | 'solid'): EdaCreated;
    get(id: string): Promise<EdaPrimitive | undefined>;
  };
  pcb_PrimitivePolyline: EdaRemovable & {
    create(net: string, layer: number, points: number[][], width: number, lock?: boolean): EdaCreated;
  };
  pcb_PrimitiveRegion: EdaRemovable & {
    create(layer: number, polygon: EdaPolygon, prohibit: string[], lock: boolean): EdaCreated;
    create(options: {layer: number; polygon: EdaPolygon; prohibitTypes: string[]}): EdaCreated;
  };
  pcb_PrimitivePour: EdaRemovable & {
    createCutout?(layer: number, polygon: EdaPolygon): EdaCreated;
    createNoSolidRegion?(layer: number, polygon: EdaPolygon): EdaCreated;
    rebuildAllCopperRegions(): Promise<boolean>;
  };
  pcb_MathPolygon: {
    createPolygon(path: (string | number)[] | number[][]): EdaPolygon | undefined;
    convertImageToComplexPolygon(image: Blob | Uint8Array, width: number, height: number, tolerance: number,
      simplification: number, smoothing: number, despeckle: number, white: boolean, invert: boolean): Promise<EdaPolygon | undefined>;
  };
  pcb_PrimitiveImage: EdaRemovable & {
    create(x: number, y: number, polygon: EdaPolygon, layer: number, width: number, height: number,
      rotation: number, mirror: boolean, lock: boolean): EdaCreated;
  };
  pcb_Document: {
    beginCommandGroup(name: string): Promise<{ groupId: string } | string | false>;
    commitCommandGroup(id: string): Promise<boolean>;
    rollbackCommandGroup(id: string): Promise<boolean>;
    save(uuid?: string): Promise<boolean>;
    getRatlines(options?: {cursor?: string; limit?: number}): Promise<object[] | EdaRatlinesPage>;
  };
  pcb_Drc: {
    getAllDifferentialPairs(): Promise<(string | {
      name?: string; pairName?: string; id?: string; positiveNet?: string; negativeNet?: string;
      positive_net?: string; negative_net?: string; positive?: string; negative?: string;
      posNet?: string; negNet?: string; p?: string; n?: string;
    })[]>;
    getAllEqualLengthNetGroups(): Promise<(string | {
      name?: string; groupName?: string; id?: string; nets?: string[]; netNames?: string[];
    })[]>;
    createDifferentialPair(name: string, pos: string, neg: string): Promise<boolean>;
    createEqualLengthNetGroup(name: string): Promise<boolean>;
    addNetToEqualLengthNetGroup(name: string, net: string): Promise<boolean>;
    getCurrentRuleConfiguration(): Promise<Record<string, unknown>>;
    getRegionRules(): Promise<{type?: string; name?: string; 'Safe Spacing'?: string}[]>;
    overwriteRegionRules(rules: object[]): Promise<boolean>;
    checkDetailed(options?: object | boolean, show?: boolean): Promise<EdaDrcReport>;
    check(): Promise<boolean | number | EdaDrcItem[]>;
  };
  pcb_Event: {
    addPrimitiveEventListener: EdaListener;
    addNetEventListener: EdaListener;
    removeEventListener(id: string): void | Promise<boolean>;
  };
  pcb_Net: {
    getNetLength(net: string): Promise<number | {length?: number; totalLength?: number; value?: number} | undefined>;
    highlightNet(net: string): Promise<boolean>;
    unhighlightNet(net: string): Promise<boolean>;
    unhighlightAllNets(): Promise<boolean>;
    unselectAllNets(): Promise<boolean>;
  };
  pcb_SelectControl: {
    clearSelected(): Promise<boolean>;
    doSelectPrimitives(ids: string[]): Promise<boolean>;
    doCrossProbeSelect(refs: string[], pins: string[], nets: string[], select: boolean, zoom: boolean): Promise<boolean>;
  };
  pcb_Layer: {
    getAllLayers(): Promise<{
      id?: number; name?: string; color?: string; layerId?: number; layerName?: string;
      customName?: string; layerColor?: string; rgba?: string;
    }[]>;
    getLayerColor(id: number): Promise<string>;
  };
  pcb_ManufactureData: {
    get3DFile(name?: string, format?: 'step' | 'obj',
      elements?: Array<'Component Model' | 'Via' | 'Silkscreen' | 'Wire In Signal Layer'>,
      mode?: 'Outfit' | 'Parts', autoGenerateModels?: boolean):
      Promise<File | Blob | string | ArrayBuffer | Uint8Array | EdaModelExport | undefined>;
  };
}
declare const eda: EdaHost;

interface Window {
  eda?: EdaHost;
  doNotTrack?: string;
  state?: typeof state;
  AboutExport3D?: typeof AboutExport3D;
  __EPRJ_EXPORT_3D__?: typeof AboutExport3D;
  AboutPanelDrawing?: typeof AboutPanelDrawing;
  __EPRJ_PANEL_DRAWING__?: typeof AboutPanelDrawing;
  AboutScalePreview?: typeof AboutScalePreview;
  __EPRJ_SCALE_PREVIEW__?: typeof AboutScalePreview;
  EprjPhysScaleUtils?: Pick<typeof AboutScalePreview,
    'formatPhysicalLength' | 'parseDimensionInput' | 'convertToMm' |
    'convertFromMm' | 'formatInUnit' | 'selectAutoCalibrationRef'>;
  EprjPcbCanvasEngine?: typeof PcbCanvasEngine;
  PcbCanvasEngine?: typeof PcbCanvasEngine;
  EpIntentPresets?: typeof EpIntentPresets;
  EpProvenance?: typeof EpProvenance;
  EpOtaCatalogs?: typeof EpOtaCatalogs;
  EpSpotlightGuide?: typeof EDS.SpotlightGuide;
  __epStampCanvas?(canvas: HTMLCanvasElement): void;
  __epIntentPresetsCache?: {version: string; categories: Record<string, object[]>};
  __epStackupPresetsCache?: {id: string; name: string}[];
  EprjPhysShell?: Partial<EprjWorkbenches> & {foldWorkbenchToPcb?: typeof foldWorkbenchToPcb};
  __EPRJPHYS_EDS__?: EprjWorkbenches & {
    router: typeof Router;
    store: typeof AppStore;
    bus: typeof Bus;
    eds: typeof EDS;
    normalizeError: typeof normalizeError;
    truncateErrorText: typeof truncateErrorText;
    setTheme(theme: string): void;
  };
}
interface EprjWorkbenches {
  topologyWorkbench: typeof TopologyWorkbench;
  gndWorkbench: typeof GndWorkbench | null;
  silkscreenWorkbench: typeof SilkscreenWorkbench | null;
  filterWorkbench: typeof FilterWorkbench | null;
  mechanicalExportWorkbench: typeof MechanicalExportWorkbench | null;
  aboutWorkbench: typeof AboutWorkbench | null;
}

// Shared panel helpers injected into the iframe at bundle time.
declare const BUILT_IN_METRIC_CATALOG: {
  metrics?: Record<string, any>[];
  rules?: Record<string, any>[];
  stages?: Record<string, any>[];
  aliases?: Record<string, string>;
} | undefined;
declare const PANEL_COLLAPSE_MIN_PX: 80;
declare function localPanelFrame(): HTMLIFrameElement | null;
declare function isElementVisuallyCollapsed(hostWin: Window, frame: HTMLIFrameElement | null): boolean;
declare function returnPanelFocus(
  hostWin: Window, frame: HTMLIFrameElement | null, root?: Element | null, localDoc?: Document,
  forwardEscape?: (hostWin: Window, hostDoc: Document, targetEl: Element) => boolean,
): boolean;
