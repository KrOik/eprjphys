# Third-Party Notices

This project adapts 2D PCB canvas rendering concepts and architectural patterns
from the following open-source software projects. All external URLs and
upstream attributions are recorded in this file; the bundled offline iframe UI
contains zero external network links.

---

## 1. @tscircuit/circuit-to-canvas

- **Upstream Repository**: https://github.com/tscircuit/circuit-to-canvas
- **License**: MIT License
- **Usage in EprjPhys**: Architectural inspiration for the pure-2D HTML5 Canvas
  PCB scene rendering pipeline in `jlc-extension/iframe/src/js/pcb_canvas_engine.js`
  (world-to-screen affine camera transform with Y-up board coordinates, layered
  copper pour/trace/pad/via drawing order, rounded trace caps, and drill-hole
  cutouts).

```text
MIT License

Copyright (c) tscircuit contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## 2. InteractiveHtmlBom

- **Upstream Repository**: https://github.com/openscopeproject/InteractiveHtmlBom
- **License**: MIT License
- **Usage in EprjPhys**: Architectural inspiration for interactive 2D PCB
  viewport navigation and highlighting in `jlc-extension/iframe/src/js/pcb_canvas_engine.js`
  (cursor-anchored wheel zoom, drag pan, fit-to-board reset, even-odd polygon
  cutout rendering, component courtyard/pad highlighting, and net/via dimming
  for visual focus).

```text
MIT License

Copyright (c) 2018-2025 InteractiveHtmlBom contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
