# three.js 0.188.0 (vendored)

The browser client's 3D model view uses [three.js](https://threejs.org/)
(MIT, see `LICENSE`). The app's Content Security Policy allows only
same-origin scripts, so the library is vendored rather than loaded from a CDN.
It is imported lazily, the first time the 3D view opens.

Source: `https://registry.npmjs.org/three/-/three-0.188.0.tgz`
(npm integrity `sha512-GaivmqgAanchd5Jcw3qV2BY6HwWjkJsYDIuG7MHFNAiVFqrJJjgUtZR+wfCNNIfoWb7pFGcI5nywzfeyvCamYg==`).

| File | Package path | SHA-256 |
|---|---|---|
| `three.core.js` | `build/three.core.js` (unchanged) | `d1b39908842386771ba74ea324af1e0e9778f9c3667a95fb2e4bef07038519a7` |
| `three.module.js` | `build/three.module.js` (unchanged) | `39285d39d35cc2200d6f702a4ecdd72289ee905fdc47efee823b3b254221e25d` |
| `OrbitControls.js` | `examples/jsm/controls/OrbitControls.js` (upstream `8801a6fb…3de01`) | `6a07fcb47f668ed8de06761abb566aaf7ddb02010b839daf0901cb3e8415d465` |
| `TransformControls.js` | `examples/jsm/controls/TransformControls.js` (upstream `149227b6…251f96`) | `c35af9cce773d6448b43a5a1c1c52f8f275c7b293d73c35f8d68c88bf44aac6d` |
| `LICENSE` | `LICENSE` (unchanged) | `8b378ebe60e2fe500158cb0ac71cb5e8b7d92953c2abcc63a0eb90499653b5bc` |

One edit in each control: `OrbitControls.js` line 12 and
`TransformControls.js` line 22 import from `'./three.module.js'` instead of
the bare specifier `'three'`, because resolving a bare specifier
needs an inline import map, which the CSP forbids.

To upgrade, download and verify the new tarball, copy the same files into a
new `three-<version>/` directory, repeat the two edits, update the path in
`model-viewer.js`, the server's static allowlist and `pyproject.toml`, and
record the new hashes here. The version is in the path so these files can be
served as immutable.
