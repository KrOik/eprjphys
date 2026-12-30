# Third-Party Notices

This project adapts 2D PCB canvas rendering concepts, implicit blind
watermarking algorithms, and zero-PII telemetry architecture/protocol patterns
from the following open-source software projects. All external URLs and
upstream attributions are recorded in this file; the bundled offline iframe UI
(`jlc-extension/iframe/index.html`) and standalone HTML reports contain zero
external network links, and the Python engine adapts these algorithms using
Python standard library + NumPy without adding new runtime PyPI dependencies.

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

---

## 3. blind_watermark

- **Upstream Repository**: https://github.com/guofei9987/blind_watermark
- **License**: MIT License
- **Usage in EprjPhys**: Algorithmic foundation for the 2D Haar DWT + block
  DCT + SVD quantization index modulation (QIM) blind image watermarking codec
  and periodic frequency-domain tile modulation implemented in pure NumPy +
  Python stdlib (`zlib`/`struct`) in `src/eprjphys/core/watermark.py`
  (`embed_dwt_dct_svd_rgba`, `extract_dwt_dct_svd`, `embed_screen_tile_rgba`,
  `extract_screen_watermark`), enabling blind extraction without original
  reference images and without `PIL`/`cv2`/`scipy.fft` dependencies.

```text
MIT License

Copyright (c) 2019-2025 Guofei (guofei9987) and contributors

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

## 4. invisible-watermark

- **Upstream Repository**: https://github.com/ShieldMnt/invisible-watermark
- **License**: MIT License
- **Usage in EprjPhys**: Algorithmic inspiration for the YUV luminance-channel
  DWT-DCT-SVD blind watermarking pipeline (keyed block shuffling, singular-value
  quantization embedding, and blind decoding without the source image) adapted
  into `src/eprjphys/core/watermark.py` for exported heatmaps, PNG images, and
  extension assets (`images/logo.png`).

```text
MIT License

Copyright (c) 2020-2025 ShieldMnt and contributors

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

## 5. text_blind_watermark

- **Upstream Repository**: https://github.com/guofei9987/text_blind_watermark
- **License**: MIT License
- **Usage in EprjPhys**: Algorithmic inspiration for invisible zero-width blind
  text watermarking (keyed bit-stream encoding, invisible delimiter framing,
  and substring-resilient blind extraction across Markdown, HTML, CSV, and
  clipboard copy-paste workflows) adapted into `src/eprjphys/core/watermark.py`
  (`weave_text_watermark`, `extract_text_watermark`) and
  `jlc-extension/iframe/src/js/telemetry_watermark.js`.

```text
MIT License

Copyright (c) 2020-2025 Guofei (guofei9987) and contributors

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

## 6. stegcloak

- **Upstream Repository**: https://github.com/KuroLabs/stegcloak
- **License**: MIT License
- **Usage in EprjPhys**: Architectural inspiration for keyed stream whitening
  and compact invisible Unicode codepoint encoding (mapping authenticated
  128-bit `EPWM v1` frames into Unicode Variation Selectors Supplement
  `U+E0100`–`U+E010F` framed by Word Joiner `U+2060`) in
  `src/eprjphys/core/watermark.py` and
  `jlc-extension/iframe/src/js/telemetry_watermark.js` so copied report excerpts
  preserve provenance cleanly across editors, browsers, and chat tools.

```text
MIT License

Copyright (c) 2020-2025 KuroLabs and contributors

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

## 7. watermark-js-plus

- **Upstream Repository**: https://github.com/zhensherlock/watermark-js-plus
- **License**: MIT License
- **Usage in EprjPhys**: Architectural inspiration for the tamper-resistant
  full-viewport repeating watermark overlay (`position: fixed; inset: 0;
  pointer-events: none` Data-URI tile backdrop protected by `MutationObserver`
  against DOM deletion or attribute tampering) adapted as a 100% offline,
  zero-external-link module in `jlc-extension/iframe/src/js/telemetry_watermark.js`,
  `src/eprjphys/report/html_report.py`, and `src/eprjphys/vcs/visual_diff.py`.

```text
MIT License

Copyright (c) 2022-2025 zhensherlock and contributors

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

## 8. PostHog (`posthog-python` & `posthog-js-lite`)

- **Upstream Repositories**:
  - https://github.com/PostHog/posthog-python
  - https://github.com/PostHog/posthog-js-lite
- **License**: MIT License
- **Usage in EprjPhys**: Architectural inspiration for non-blocking batched
  event capture, bounded local spooling/flushing, exponential backoff retry,
  and the PostHog `/batch/` JSON wire protocol implemented in pure Python
  stdlib (`src/eprjphys/core/telemetry.py`) and the loopback-only frontend
  collector (`jlc-extension/iframe/src/js/telemetry_watermark.js`).

```text
MIT License

Copyright (c) 2020-2025 PostHog, Inc. and contributors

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

## 9. Umami

- **Upstream Repository**: https://github.com/umami-software/umami
- **License**: MIT License
- **Usage in EprjPhys**: Architectural inspiration for cookieless, privacy-first,
  zero-PII interaction telemetry and the `/api/send` custom-event HTTP payload
  adapter implemented in `src/eprjphys/core/telemetry.py` (`TelemetryExporter`
  `umami` provider).

```text
MIT License

Copyright (c) 2020-2025 Umami Software, Inc. and contributors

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

## 10. OpenTelemetry Python & OTLP Specification

- **Upstream Repositories**:
  - https://github.com/open-telemetry/opentelemetry-python
  - https://github.com/open-telemetry/opentelemetry-proto
- **License**: Apache License, Version 2.0
- **Usage in EprjPhys**: Wire-format specification and structured telemetry
  attribute semantics for the stdlib OTLP/HTTP JSON (`POST /v1/logs`
  `resourceLogs`) exporter adapter in `src/eprjphys/core/telemetry.py`
  (`TelemetryExporter` `otlp` provider).

```text
                                 Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   Copyright (c) OpenTelemetry Authors

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.
```


---

## Optional numerical backends for board integrity

The optional FEM extra calls [scikit-fem](https://github.com/kinnala/scikit-fem)
for P1 sheet assembly. The optional MKL extra uses
[PyPardiso](https://github.com/haasad/PyPardiso) for real sparse systems.
Neither package is required by the default solver. The MKL runtime is resolved
separately by the package manager and is subject to its own distribution terms.

### scikit-fem

~~~text
Copyright 2018-26 scikit-fem developers

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
this list of conditions and the following disclaimer in the documentation
and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its contributors
may be used to endorse or promote products derived from this software without
specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION)
HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT
LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT
OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
~~~

### PyPardiso

~~~text
Copyright (c) 2016, Adrian Haas and ETH Zürich
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

Redistributions of source code must retain the above copyright notice, this
list of conditions and the following disclaimer. Redistributions in binary
form must reproduce the above copyright notice, this list of conditions and the
following disclaimer in the documentation and/or other materials provided
with the distribution.
Neither the name of ETH Zürich nor the names of its contributors may be used
to endorse or promote products derived from this software without specific
prior written permission.
THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
~~~

### File formats and numerical references

The network readers and field models are independent implementations.
The [IBIS Touchstone specification](https://www.ibis.org/touchstone_ver2.0/)
defines single-ended network data and matrix order. Diode junction and transit
parameters follow the [SPICE model documentation](https://ngspice.sourceforge.io/docs/ngspice-manual.pdf).
The partial inductance calculations use the parallel filament integral discussed by
[Hoer and Love (1965)](https://nvlpubs.nist.gov/nistpubs/jres/69c/jresv69cn2p127_a1b.pdf).

The quasi-static cross-section solver, channel and fabrication models, and interface screening budgets are independent implementations. See [model references](docs/si-models.md) for the public literature and specifications. No source code or data tables from kisi or js_2d_fields are bundled.

## Hat Labs KiStitch

[hatlabs/kistitch](https://github.com/hatlabs/kistitch) provided the conceptual
reference for the four-stage via workflow, barrel-to-barrel geodesic return
distance and pour coverage classification. EprjPhys independently implements
the grid, exact distance transform, SciPy CSR shortest paths, and LC EDA
transaction logic. No upstream source code is bundled.

[Upstream MIT license](https://github.com/hatlabs/kistitch/blob/main/LICENSE)

```text
MIT License

Copyright (c) 2025 Hat Labs Oy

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


## EprjPhys Built-in Reference Board（Original Apache-2.0 Dataset）

The bundled example PCB archive `src/eprjphys/demo/eprjphys_demo.epro2` (along with
its power-intent sidecar `src/eprjphys/demo/power-intent.yaml` and precomputed offline
snapshot `src/eprjphys/demo/demo_snapshot.json`) is an original synthetic two-layer
embedded controller reference board authored specifically for EprjPhys:

- Generator source: `scripts/build_demo_board.py` (deterministic build)
- License: Apache License, Version 2.0 (Apache-2.0) — same license as EprjPhys (`LICENSE`)
- Provenance: Original first-party synthetic PCB geometry (`USB1` -> `LDO1` -> `U1`,
  `+5V` and `3V3` rails, copper pours, vias, and generic footprints). It contains no
  third-party copyleft or proprietary hardware design files, footprints, or silkscreen
  artwork.


## Silkscreen Reference Vector Marks (Wikimedia Commons & Third-Party Trademarks)

The 26 reference SVG symbols stored under `jlc-extension/assets/silkscreen_sources/`
(and embedded in `jlc-extension/iframe/src/js/silkscreen_catalog.js`) were retrieved from
Wikimedia Commons (each entry's exact source URL, description page, SHA-256 hash, and
license hint are recorded in `jlc-extension/assets/silkscreen_sources/manifest.json`):

- Regulatory, environmental, and safety symbols (CE, CCC, FCC, UKCA, PSE, EAC, WEEE,
  RoHS, China RoHS EFUP-e/50, ISO 7000-1135 Recycling, ISO 7000-1641 Operator's Manual,
  IEC 60417-5134/5019/5172/5957, ISO 7010 P010/W001/W004/W012/W017) — retrieved from
  Wikimedia Commons (Public domain / CC0 statutory graphic symbols; verified by license
  allowlist in `scripts/fetch_silkscreen_svgs.py`).
- Certification and organization marks (UL Listed, UL Recognized Component, ISO Globe
  Mark, OSHWA Open Source Hardware logo) — retrieved from Wikimedia Commons.

**Trademark & Compliance Notice**:
All third-party certification marks, regulatory marks, and organization logos (including
UL, UR, ISO, OSHW, CE, FCC, CCC, UKCA, PSE, EAC, and others) remain the registered
trademarks or statutory marks of their respective owners/authorities. EprjPhys is not
affiliated with, endorsed by, or authorized by any of these organizations. These vector
assets are provided solely as PCB silkscreen layout references; users are solely
responsible for obtaining valid certification or written trademark authorization before
placing any regulated or trademarked symbol on a manufactured product.

---

## easyeda/easyeda-eprj3-skill

- **Upstream Repository**: https://github.com/easyeda/easyeda-eprj3-skill
- **License**: MIT License
- **Scope of Algorithm Adaptation in EprjPhys**: Algorithmic and rule-contract
  adaptation for deterministic PCB/schematic verification implemented independently
  in Python (standard library, NumPy, and Shapely), without bundling upstream
  JavaScript source code, offline board generation recipes, or static component
  template libraries:
  - V4 `.eprj3` / `.epro2` container format integrity rules (`validate.js` ->
    `src/eprjphys/adapters/jlc_format_audit.py`);
  - True-polygon pad, solder-mask dam, internal cutout, and Layer 48 body clearance
    checks (`padcheck.js` -> `src/eprjphys/solvers/padcheck_2d.py`);
  - Local copper DRC and JLCPCB DFM precheck rules `D001–D014` with filled-pour
    coverage verification (`drc.js` -> `src/eprjphys/solvers/copper_dfm.py`);
  - Local 3D component-body OBJ mesh segmentation, BVH triangle intersection,
    voxelized shared-volume estimation, and height/coverage audit (`audit3d.js` ->
    `src/eprjphys/solvers/collision_3d.py`, `src/eprjphys/adapters/obj_mesh_loader.py`);
  - Declarative placement/routing review (`pcb.review` `R001–R104`) and electrical
    design intent (`intent.js` `I001–I008`) verification
    (`src/eprjphys/solvers/declarative_assertions.py`,
    `src/eprjphys/core/engineering_values.py`);
  - Schematic ERC (`E001–E008`, `W001–W003`), schematic-to-PCB pin parity netcheck,
    schematic layout readability lint (`L001–L010`), and `eprj3-netlist-audit/1`
    audit bundle schema (`erc.js`, `netcheck.js`, `lint-layout.js`, `netlist.js` ->
    `src/eprjphys/solvers/electrical_audit.py`);
  - Headless `lceda-pro --owner` hidden session lifecycle and diagnostic patterns
    (`cli.js`, `eda.js` -> `src/eprjphys/adapters/lceda_cli.py`).

```text
MIT License

Copyright (c) 2026 easyeda-eprj3-skill contributors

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

## three (Three.js)

- **Upstream Repository**: https://github.com/mrdoob/three.js
- **Package**: `three` (`^0.180.0`, declared in `scene/package.json`)
- **License**: MIT License
- **Usage in EprjPhys**: Interactive 3D product showcase rendering in `scene/`.

```text
The MIT License

Copyright © 2010-2025 three.js authors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

---

## Noto Serif SC

- **Upstream Repository**: https://github.com/notofonts/noto-cjk
- **License**: SIL Open Font License, Version 1.1 (SIL OFL-1.1)
- **Usage in EprjPhys**: Subset display headline font bundled at
  `scene/media/headlines.woff2` and loaded via `@font-face` in `scene/style.css`
  (upstream license file also kept at `scene/media/OFL.txt`).

```text
Copyright 2012 Google Inc. All Rights Reserved.

This Font Software is licensed under the SIL Open Font License,
Version 1.1.

This license is copied below, and is also available with a FAQ at:
http://scripts.sil.org/OFL

-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font
creation efforts of academic and linguistic communities, and to
provide a free and open framework in which fonts may be shared and
improved in partnership with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply to
any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software
components as distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to,
deleting, or substituting -- in part or in whole -- any of the
components of the Original Version, by changing formats or by porting
the Font Software to a new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION & CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed,
modify, redistribute, and sell modified and unmodified copies of the
Font Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components, in
Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the
corresponding Copyright Holder. This restriction only applies to the
primary font name as presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created using
the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
```
