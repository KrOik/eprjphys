// Provided by @@stitch-canvas from src/eprjphys/report/stitch_canvas.py.
declare const StitchCanvas: {
  decode(map: { data: string; nx: number; ny: number }): { values: Float32Array };
  draw(canvas: HTMLCanvasElement, report: object | null, map: object | null,
    project: (x: number, y: number) => number[], plan: object | null,
    alpha?: number, dpr?: number): void;
};
declare var isUnassignedNetName: ((net: string) => boolean) | undefined;

// Provided by @@provenance-copy from src/eprjphys/report/provenance_copy.py.
declare const EDS_PROVENANCE_COPY: {
  disclaimer_zh: string;
  disclaimer_en: string;
  labels: Record<string, string>;
};

// Provided by @@demo-snapshot from src/eprjphys/demo/demo_snapshot.json.
declare const BUILT_IN_DEMO_SNAPSHOT: {
  inspect?: Record<string, any>;
  scene?: Record<string, any>;
  analyses?: Record<string, any>;
  default_rail?: string;
} | null | undefined;
