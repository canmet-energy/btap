# three-mesh-bvh 0.10.1 (vendored)

The 3D model view uses [three-mesh-bvh](https://github.com/gkjohnson/three-mesh-bvh)
(MIT, see `LICENSE`) to build a bounding-volume hierarchy over each pick mesh,
so hover and click picking stay fast on large models. It is vendored for the
same Content Security Policy reason as `../three-0.188.0/`, and imported
lazily with it.

Source: `https://registry.npmjs.org/three-mesh-bvh/-/three-mesh-bvh-0.10.1.tgz`
(npm integrity `sha512-iFaMOwSfUV34x6t5b5rxjfQ/uiobViRUh2xEZhFsNjsFB20mYeNfSSkLgSibysLuxMA0yPXhSrXiTvZNBjKRIw==`;
peer dependency `three >= 0.159.0`).

| File | Package path | SHA-256 |
|---|---|---|
| `index.module.js` | `build/index.module.js` (upstream `d73ee333…6e01f4`) | `cc4312b86f05b50fe4e0e3902ee9bf370906e4d3deabcace025647f029b08a01` |
| `LICENSE` | `LICENSE` (unchanged) | `b106ef6198a9862ed2b5b873e944ecf3583c631a84a7462d400ecc1910ce7fee` |

One edit: line 1 imports from `'../three-0.188.0/three.module.js'` instead of
the bare specifier `'three'`. The trailing `sourceMappingURL` comment is
upstream's; the map is not vendored, so developer tools report it missing.

To upgrade, download and verify the new tarball, confirm its `three` peer
range covers the vendored three.js, copy the same files into a new
`three-mesh-bvh-<version>/` directory, repeat the edit (pointing at the
current three directory), update the path in `model-viewer.js`, the server's
static allowlist and `pyproject.toml`, and record the new hashes here.
