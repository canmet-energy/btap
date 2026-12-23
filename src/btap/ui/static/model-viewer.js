"use strict";

// Interactive 3D view of the model's Space geometry, linked to the Building
// tree: a click selects a story, space or surface and reveals it in the tree;
// selecting in the tree highlights the matching geometry here. three.js is
// vendored and imported lazily, the first time the view opens. A section box
// clips the view. With ``editable`` (off by default: Facility is a viewer and
// selector), a selected Space can also be moved by dragging a gizmo or by
// typed distances; a move is one validated, undoable model command. That mode
// is kept as the starting point for a later geometry editor.

const THREE_DIR = "./vendor/three-0.188.0";
const BVH_MODULE = "./vendor/three-mesh-bvh-0.10.1/index.module.js";
const UNASSIGNED = "unassigned-spaces";
const OPENING_OFFSET_M = 0.02;
const SECTION_MARGIN_M = 0.5;
const FOOT_M = 0.3048;
// Snap steps in display units; index 0 is "off".
const SNAP_STEPS = { SI: [0, 0.1, 0.5, 1], IP: [0, 0.5, 1, 2] };
const AXES = ["x", "y", "z"];
const FIGURE_HEIGHT_M = 6 * FOOT_M;

const COLORS = {
  wall: 0xccb98a,
  wallInterior: 0xe9e1c9,
  roof: 0xa3524a,
  ceilingInterior: 0xd8cfc6,
  floor: 0x8f8f8f,
  floorInterior: 0xc9c9c9,
  ground: 0x7d6f5d,
  window: 0x5b9bd5,
  door: 0x7a5230,
  edge: 0x40464d,
  highlightEdge: 0xff7a00,
  sectionBox: 0x1f6feb,
  ground: 0x4caf50,
  groundGrid: 0x2e7d32,
  axisX: 0xd32f2f,
  axisY: 0x2e7d32,
  axisZ: 0x1565c0,
  figure: 0x263238,
};

function surfaceColor(surface) {
  const interior = surface.outside_boundary_condition === "Surface";
  if (surface.surface_type === "Wall") return interior ? COLORS.wallInterior : COLORS.wall;
  if (surface.surface_type === "RoofCeiling") return interior ? COLORS.ceilingInterior : COLORS.roof;
  if (surface.surface_type === "Floor") {
    if (interior) return COLORS.floorInterior;
    return /Ground|Foundation/.test(surface.outside_boundary_condition || "")
      ? COLORS.ground : COLORS.floor;
  }
  return COLORS.wall;
}

function openingColor(subSurface) {
  return /Door/.test(subSurface.surface_type) && !/Glass/.test(subSurface.surface_type)
    ? COLORS.door : COLORS.window;
}

// Newell's method: robust for any planar (also non-convex) polygon. Returns a
// unit normal, or null for degenerate input.
function newellNormal(points) {
  let x = 0;
  let y = 0;
  let z = 0;
  for (let i = 0; i < points.length; i += 1) {
    const [ax, ay, az] = points[i];
    const [bx, by, bz] = points[(i + 1) % points.length];
    x += (ay - by) * (az + bz);
    y += (az - bz) * (ax + bx);
    z += (ax - bx) * (ay + by);
  }
  const length = Math.hypot(x, y, z);
  return length > 1e-12 ? [x / length, y / length, z / length] : null;
}

export function createModelViewer({
  state, root, api, t, tf, onPick, onMove, editable = false,
}) {
  let THREE;
  let OrbitControls;
  let TransformControls;
  let MeshBVH;
  let acceleratedRaycast;
  let three;
  let request = 0;
  let mountedSession;
  let pickLevel = "space";
  let cutAbove = false;
  let showReference = true;
  let highlighted = null;
  let records = [];
  let layers = [];
  let highlightEdges;
  let bounds;
  let offset = [0, 0, 0];
  let renderQueued = false;
  let hoverQueued = null;
  let sectionOn = false;
  let sectionBox = null; // Building-frame {min, max}, so it survives a re-centred refresh
  let boxHelper;
  let moveOn = false;
  let moving = false;
  let snapIndex = 2;
  let transform;
  let proxy;
  let preview;
  let dragStart;

  async function loadLibrary() {
    if (THREE) return;
    const [core, orbit, gizmo, bvh] = await Promise.all([
      import(`${THREE_DIR}/three.module.js`),
      import(`${THREE_DIR}/OrbitControls.js`),
      import(`${THREE_DIR}/TransformControls.js`),
      import(BVH_MODULE),
    ]);
    THREE = core;
    OrbitControls = orbit.OrbitControls;
    TransformControls = gizmo.TransformControls;
    MeshBVH = bvh.MeshBVH;
    acceleratedRaycast = bvh.acceleratedRaycast;
  }

  const imperial = () => state.unitSystem === "IP";
  const unitLabel = () => (imperial() ? "ft" : "m");
  const toDisplay = (metres) => (imperial() ? metres / FOOT_M : metres);
  const toMetres = (value) => (imperial() ? value * FOOT_M : value);
  const snapMetres = () => toMetres(SNAP_STEPS[imperial() ? "IP" : "SI"][snapIndex]);
  const formatLength = (metres) => `${toDisplay(metres).toFixed(2)} ${unitLabel()}`;

  function webglAvailable() {
    try {
      const canvas = document.createElement("canvas");
      return Boolean(canvas.getContext("webgl2") || canvas.getContext("webgl"));
    } catch {
      return false;
    }
  }

  function status(message) {
    const node = root.querySelector(".model-viewer-status");
    if (node) node.textContent = message || "";
  }

  function button(key, action, className = "secondary") {
    const node = document.createElement("button");
    node.type = "button";
    node.className = className;
    node.dataset.labelKey = key;
    node.textContent = t(key);
    node.addEventListener("click", action);
    return node;
  }

  function shell() {
    if (root.querySelector(".model-viewer-stage")) {
      for (const node of root.querySelectorAll("[data-label-key]")) {
        node.textContent = t(node.dataset.labelKey);
      }
      root.querySelector(".model-viewer-stage").setAttribute("aria-label", t("viewer.canvas_label"));
      renderUnits();
      return;
    }
    const heading = document.createElement("h2");
    heading.dataset.labelKey = "viewer.title";
    heading.textContent = t("viewer.title");
    const help = document.createElement("p");
    help.className = "small";
    help.dataset.labelKey = "viewer.help";
    help.textContent = t("viewer.help");
    const toolbar = document.createElement("div");
    toolbar.className = "button-row model-viewer-toolbar";
    const levelLabel = document.createElement("label");
    levelLabel.className = "model-viewer-level";
    const levelText = document.createElement("span");
    levelText.dataset.labelKey = "viewer.select_level";
    levelText.textContent = t("viewer.select_level");
    const level = document.createElement("select");
    level.className = "model-viewer-level-select";
    for (const value of ["story", "space", "surface"]) {
      const option = new Option(t(`viewer.level_${value}`), value);
      option.dataset.labelKey = `viewer.level_${value}`;
      level.add(option);
    }
    level.value = pickLevel;
    level.addEventListener("change", () => { pickLevel = level.value; });
    levelLabel.append(levelText, level);
    const cutLabel = document.createElement("label");
    cutLabel.className = "check-label model-viewer-cut";
    const cut = document.createElement("input");
    cut.type = "checkbox";
    cut.checked = cutAbove;
    cut.addEventListener("change", () => {
      cutAbove = cut.checked;
      applyClipping();
    });
    const cutText = document.createElement("span");
    cutText.dataset.labelKey = "viewer.cut_above";
    cutText.textContent = t("viewer.cut_above");
    cutLabel.append(cut, cutText);
    const referenceLabel = document.createElement("label");
    referenceLabel.className = "check-label model-viewer-cut";
    const reference = document.createElement("input");
    reference.type = "checkbox";
    reference.checked = showReference;
    reference.addEventListener("change", () => {
      showReference = reference.checked;
      if (three?.reference) three.reference.visible = showReference;
      root.dataset.reference = showReference ? "on" : "";
      render();
    });
    const referenceText = document.createElement("span");
    referenceText.dataset.labelKey = "viewer.ground_axes";
    referenceText.textContent = t("viewer.ground_axes");
    referenceLabel.append(reference, referenceText);
    toolbar.append(
      levelLabel,
      cutLabel,
      referenceLabel,
      button("viewer.reset", () => frame("iso")),
      button("viewer.top", () => frame("top")),
      button("viewer.fit", () => frame("selection")),
    );
    const section = sectionControls();
    const move = editable ? moveControls() : null;
    const stage = document.createElement("div");
    stage.className = "model-viewer-stage";
    stage.tabIndex = 0;
    stage.setAttribute("role", "img");
    stage.setAttribute("aria-label", t("viewer.canvas_label"));
    const hover = document.createElement("div");
    hover.className = "model-viewer-hover";
    hover.hidden = true;
    stage.append(hover);
    const message = document.createElement("p");
    message.className = "status model-viewer-status";
    message.setAttribute("aria-live", "polite");
    root.append(...[heading, help, toolbar, section, move, message, stage].filter(Boolean));
    renderUnits();
  }

  function labelled(key, control, className = "model-viewer-field") {
    const label = document.createElement("label");
    label.className = className;
    const text = document.createElement("span");
    text.dataset.labelKey = key;
    text.textContent = t(key);
    label.append(text, control);
    return label;
  }

  function sectionControls() {
    const section = document.createElement("div");
    section.className = "model-viewer-section";
    const toggle = document.createElement("input");
    toggle.type = "checkbox";
    toggle.className = "model-viewer-section-toggle";
    const ranges = document.createElement("div");
    ranges.className = "model-viewer-section-ranges";
    ranges.hidden = true;
    toggle.addEventListener("change", () => {
      sectionOn = toggle.checked;
      ranges.hidden = !sectionOn;
      if (sectionOn && !sectionBox) sectionBox = selectionBox();
      syncRanges();
      applyClipping();
    });
    const toggleLabel = labelled("viewer.section_box", toggle, "check-label model-viewer-cut");
    toggleLabel.prepend(toggle);
    const fit = button("viewer.section_fit", () => {
      sectionBox = selectionBox();
      if (!sectionOn) toggle.click();
      syncRanges();
      applyClipping();
    });
    for (const axis of AXES) {
      for (const end of ["min", "max"]) {
        const range = document.createElement("input");
        range.type = "range";
        range.step = "0.05";
        range.dataset.axis = axis;
        range.dataset.end = end;
        range.addEventListener("input", () => {
          if (!sectionBox) return;
          const i = AXES.indexOf(axis);
          const value = Number(range.value);
          sectionBox[end][i] = end === "min"
            ? Math.min(value, sectionBox.max[i] - 0.1)
            : Math.max(value, sectionBox.min[i] + 0.1);
          syncRanges();
          applyClipping();
        });
        ranges.append(labelled(`viewer.section_${axis}_${end}`, range));
      }
    }
    section.append(toggleLabel, fit, ranges);
    return section;
  }

  function moveControls() {
    const fieldset = document.createElement("fieldset");
    fieldset.className = "model-viewer-move";
    const legend = document.createElement("legend");
    legend.dataset.labelKey = "viewer.move_title";
    legend.textContent = t("viewer.move_title");
    const drag = button("viewer.move_drag", () => {
      moveOn = !moveOn;
      attachGizmo();
      updateMoveControls();
    }, "secondary model-viewer-move-toggle");
    drag.setAttribute("aria-pressed", "false");
    drag.dataset.needsSpace = "";
    const snap = document.createElement("select");
    snap.className = "model-viewer-snap";
    snap.addEventListener("change", () => {
      snapIndex = Number(snap.value);
      if (transform) transform.translationSnap = snapMetres() || null;
    });
    const inputs = AXES.map((axis) => {
      const input = document.createElement("input");
      input.type = "number";
      input.step = "any";
      input.inputMode = "decimal";
      input.className = "model-viewer-delta";
      input.dataset.axis = axis;
      input.dataset.needsSpace = "";
      const label = labelled(`viewer.move_d${axis}`, input);
      const unit = document.createElement("span");
      unit.className = "model-viewer-unit";
      label.append(unit);
      return label;
    });
    const apply = button("viewer.move_apply", async () => {
      const values = [...fieldset.querySelectorAll(".model-viewer-delta")]
        .map((input) => (input.value.trim() === "" ? 0 : Number(input.value)));
      if (!values.every(Number.isFinite) || values.every((value) => value === 0)) {
        status(t("viewer.move_invalid"));
        return;
      }
      if (await commitMove(values.map(toMetres))) {
        for (const input of fieldset.querySelectorAll(".model-viewer-delta")) input.value = "";
      }
    });
    apply.dataset.needsSpace = "";
    const hint = document.createElement("p");
    hint.className = "small model-viewer-move-hint";
    hint.dataset.labelKey = "viewer.move_hint";
    hint.textContent = t("viewer.move_hint");
    fieldset.append(legend, drag, labelled("viewer.snap", snap), ...inputs, apply, hint);
    return fieldset;
  }

  // Unit-dependent text: the move inputs' unit and the snap step labels.
  function renderUnits() {
    for (const unit of root.querySelectorAll(".model-viewer-unit")) unit.textContent = unitLabel();
    const snap = root.querySelector(".model-viewer-snap");
    if (snap) {
      snap.replaceChildren(...SNAP_STEPS[imperial() ? "IP" : "SI"].map((step, index) => new Option(
        index ? `${step} ${unitLabel()}` : t("viewer.snap_off"), String(index),
      )));
      snap.value = String(snapIndex);
    }
    syncRanges();
    updateMoveControls();
  }

  function disposeScene() {
    if (!three) return;
    for (const layer of layers) {
      layer.mesh.geometry.dispose();
      for (const material of layer.materials) material.dispose();
      layer.pick.geometry.boundsTree = null;
      layer.pick.geometry.dispose();
      layer.pick.material.dispose();
    }
    boxHelper?.geometry.dispose();
    boxHelper?.material.dispose();
    boxHelper = undefined;
    disposePreview();
    three.edges?.geometry.dispose();
    three.edges?.material.dispose();
    highlightEdges?.geometry.dispose();
    highlightEdges?.material.dispose();
    three.reference?.traverse((node) => {
      node.geometry?.dispose();
      node.material?.map?.dispose();
      node.material?.dispose();
    });
    three.reference = undefined;
    three.scene.clear();
    layers = [];
    records = [];
    highlightEdges = undefined;
  }

  function clear() {
    request += 1;
    mountedSession = undefined;
    highlighted = null;
    sectionBox = null;
    sectionOn = false;
    moveOn = false;
    moving = false;
    disposeScene();
    if (transform) {
      transform.detach();
      transform.dispose();
      transform = undefined;
      proxy = undefined;
    }
    if (three) {
      three.resizeObserver.disconnect();
      three.controls.dispose();
      three.renderer.dispose();
      three.renderer.domElement.remove();
      three = undefined;
    }
    root.replaceChildren();
  }

  function render() {
    if (!three || renderQueued) return;
    renderQueued = true;
    requestAnimationFrame(() => {
      renderQueued = false;
      if (!three) return;
      three.renderer.render(three.scene, three.camera);
      // Where the gizmo is on screen, for tests that drag it.
      if (transform?.object) {
        const point = transform.object.position.clone().project(three.camera);
        const rect = three.renderer.domElement.getBoundingClientRect();
        root.dataset.gizmo = `${Math.round(rect.left + (point.x + 1) / 2 * rect.width)},${
          Math.round(rect.top + (1 - point.y) / 2 * rect.height)}`;
      } else {
        root.dataset.gizmo = "";
      }
    });
  }

  function mountRenderer() {
    if (three) return;
    const stage = root.querySelector(".model-viewer-stage");
    const renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.localClippingEnabled = true;
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setClearColor(0xf4f7f9);
    stage.prepend(renderer.domElement);
    const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 10000);
    camera.up.set(0, 0, 1);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.listenToKeyEvents(stage);
    controls.addEventListener("change", render);
    const scene = new THREE.Scene();
    const resizeObserver = new ResizeObserver(() => {
      const { clientWidth: width, clientHeight: height } = stage;
      if (!width || !height) return;
      renderer.setSize(width, height, false);
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
      render();
    });
    resizeObserver.observe(stage);
    three = { renderer, camera, controls, scene, resizeObserver };
    bindPointer(renderer.domElement);
  }

  // Each surface or opening becomes a record that owns a run of triangles in
  // one of two layers: opaque surfaces and translucent openings.
  function buildScene(stories) {
    disposeScene();
    let min = [Infinity, Infinity, Infinity];
    let max = [-Infinity, -Infinity, -Infinity];
    for (const story of stories) {
      for (const space of story.spaces) {
        for (const surface of space.surfaces) {
          for (const point of surface.vertices) {
            min = min.map((value, i) => Math.min(value, point[i]));
            max = max.map((value, i) => Math.max(value, point[i]));
          }
        }
      }
    }
    if (!Number.isFinite(min[0])) {
      bounds = null;
      return;
    }
    offset = min.map((value, i) => (value + max[i]) / 2);
    const surfaceLayer = { positions: [], colors: [], normals: [], triangles: [], opacity: 1 };
    const openingLayer = { positions: [], colors: [], normals: [], triangles: [], opacity: 0.6 };
    const edgePositions = [];
    const color = new THREE.Color();

    const addPolygon = (layer, vertices, normal, shift, hex, record) => {
      const points = vertices.map((point) => point.map(
        (value, i) => value - offset[i] + normal[i] * shift,
      ));
      const reference = Math.abs(normal[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0];
      const u = new THREE.Vector3(...reference).cross(new THREE.Vector3(...normal)).normalize();
      const v = new THREE.Vector3(...normal).cross(u);
      const flat = points.map((point) => new THREE.Vector2(
        point[0] * u.x + point[1] * u.y + point[2] * u.z,
        point[0] * v.x + point[1] * v.y + point[2] * v.z,
      ));
      const faces = THREE.ShapeUtils.triangulateShape(flat, []);
      if (!faces.length) return;
      const base = layer.positions.length / 3;
      color.setHex(hex);
      for (const point of points) {
        layer.positions.push(...point);
        layer.colors.push(color.r, color.g, color.b);
        layer.normals.push(...normal);
      }
      record.triangles = faces.map(([a, b, c]) => [base + a, base + b, base + c]);
      record.edges = [];
      for (let i = 0; i < points.length; i += 1) {
        const segment = [...points[i], ...points[(i + 1) % points.length]];
        edgePositions.push(...segment);
        record.edges.push(...segment);
      }
      layer.triangles.push(record);
    };

    records = [];
    for (const story of stories) {
      const storyId = story.handle || UNASSIGNED;
      for (const space of story.spaces) {
        for (const surface of space.surfaces) {
          const normal = newellNormal(surface.vertices);
          if (!normal || surface.vertices.length < 3) continue;
          const owner = {
            story: storyId,
            storyName: story.name,
            space: space.handle,
            spaceName: space.name,
          };
          const record = {
            ...owner, handle: surface.handle, name: surface.name, type: "Surface",
            surface: surface.handle,
          };
          records.push(record);
          addPolygon(surfaceLayer, surface.vertices, normal, 0, surfaceColor(surface), record);
          for (const opening of surface.subsurfaces || []) {
            if (opening.vertices.length < 3) continue;
            const child = {
              ...owner, handle: opening.handle, name: opening.name, type: "SubSurface",
              surface: surface.handle,
            };
            records.push(child);
            addPolygon(openingLayer, opening.vertices, normal, OPENING_OFFSET_M, openingColor(opening), child);
          }
        }
      }
    }
    records = records.filter((record) => record.triangles?.length);
    records.forEach((record, index) => { record.index = index; });

    for (const source of [surfaceLayer, openingLayer]) {
      if (!source.triangles.length) continue;
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position", new THREE.Float32BufferAttribute(source.positions, 3));
      geometry.setAttribute("color", new THREE.Float32BufferAttribute(source.colors, 3));
      // Each polygon's own (Newell) normal. computeVertexNormals would read
      // this unindexed corner list as consecutive triangles, leaving zero
      // normals, and so black or darkened corners, on most surfaces.
      geometry.setAttribute("normal", new THREE.Float32BufferAttribute(source.normals, 3));
      const translucent = source.opacity < 1;
      const common = { vertexColors: true, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 };
      const materials = [
        new THREE.MeshLambertMaterial({ ...common, transparent: translucent, opacity: source.opacity, depthWrite: !translucent }),
        new THREE.MeshLambertMaterial({ ...common, emissive: 0xff7a00, emissiveIntensity: 0.45 }),
        new THREE.MeshLambertMaterial({ ...common, transparent: true, opacity: 0.12, depthWrite: false }),
      ];
      const mesh = new THREE.Mesh(geometry, materials);
      mesh.renderOrder = translucent ? 2 : 1;
      // Picking uses its own never-reordered geometry (highlighting rewrites the
      // display index) with a BVH, which reorders this index as it builds;
      // each vertex therefore carries its owning record instead.
      const owner = new Int32Array(source.positions.length / 3);
      const pickIndex = [];
      for (const record of source.triangles) {
        for (const triangle of record.triangles) {
          pickIndex.push(...triangle);
          for (const vertex of triangle) owner[vertex] = record.index;
        }
      }
      const pickGeometry = new THREE.BufferGeometry();
      pickGeometry.setAttribute("position", geometry.getAttribute("position"));
      pickGeometry.setIndex(pickIndex);
      pickGeometry.boundsTree = new MeshBVH(pickGeometry);
      const pick = new THREE.Mesh(pickGeometry, new THREE.MeshBasicMaterial({ side: THREE.DoubleSide }));
      pick.raycast = acceleratedRaycast;
      pick.updateMatrixWorld(true);
      const layer = { mesh, materials, records: source.triangles, pick, owner };
      layers.push(layer);
      three.scene.add(mesh);
    }
    const edgeGeometry = new THREE.BufferGeometry();
    edgeGeometry.setAttribute("position", new THREE.Float32BufferAttribute(edgePositions, 3));
    three.edges = new THREE.LineSegments(
      edgeGeometry,
      new THREE.LineBasicMaterial({ color: COLORS.edge, transparent: true, opacity: 0.55 }),
    );
    three.scene.add(three.edges);
    three.scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8a8a, 2.2));
    const sun = new THREE.DirectionalLight(0xffffff, 1.4);
    sun.position.set(-0.6, -1, 1.4);
    three.scene.add(sun);
    bounds = new THREE.Box3(
      new THREE.Vector3(...min.map((value, i) => value - offset[i])),
      new THREE.Vector3(...max.map((value, i) => value - offset[i])),
    );
    three.reference = referenceGroup(min, max);
    three.reference.visible = showReference;
    three.scene.add(three.reference);
    root.dataset.reference = showReference ? "on" : "";
  }

  // Orientation aids, never clipped or picked: a green ground plane at z = 0
  // (with a 1 m or coarser grid) under the model and the Building-frame
  // origin, labelled X/Y/Z axes at that origin, and a 6 ft stick figure for scale.
  function referenceGroup(min, max) {
    const group = new THREE.Group();
    const origin = new THREE.Vector3(...offset.map((value) => -value));
    const size = Math.max(max[0] - min[0], max[1] - min[1], max[2] - min[2], 1);
    const margin = size * 0.25;
    const low = [Math.min(min[0], 0) - margin, Math.min(min[1], 0) - margin];
    const high = [Math.max(max[0], 0) + margin, Math.max(max[1], 0) + margin];
    const width = high[0] - low[0];
    const depth = high[1] - low[1];
    const centre = [(low[0] + high[0]) / 2 - offset[0], (low[1] + high[1]) / 2 - offset[1]];
    // Just below z = 0, so slab-on-grade floors are drawn over it.
    const groundZ = origin.z - 0.03;

    const plane = new THREE.Mesh(
      new THREE.PlaneGeometry(width, depth),
      new THREE.MeshBasicMaterial({
        color: COLORS.ground, transparent: true, opacity: 0.22,
        side: THREE.DoubleSide, depthWrite: false,
      }),
    );
    plane.position.set(centre[0], centre[1], groundZ);
    plane.renderOrder = -1;
    group.add(plane);

    const step = 10 ** Math.max(0, Math.floor(Math.log10(Math.max(width, depth) / 20)));
    const grid = [];
    for (let x = Math.ceil(low[0] / step) * step; x <= high[0]; x += step) {
      grid.push(x - offset[0], low[1] - offset[1], groundZ, x - offset[0], high[1] - offset[1], groundZ);
    }
    for (let y = Math.ceil(low[1] / step) * step; y <= high[1]; y += step) {
      grid.push(low[0] - offset[0], y - offset[1], groundZ, high[0] - offset[0], y - offset[1], groundZ);
    }
    const gridGeometry = new THREE.BufferGeometry();
    gridGeometry.setAttribute("position", new THREE.Float32BufferAttribute(grid, 3));
    const gridLines = new THREE.LineSegments(gridGeometry, new THREE.LineBasicMaterial({
      color: COLORS.groundGrid, transparent: true, opacity: 0.3, depthWrite: false,
    }));
    gridLines.renderOrder = -1;
    group.add(gridLines);

    const length = Math.max(size * 0.3, 2);
    [["X", [1, 0, 0], COLORS.axisX], ["Y", [0, 1, 0], COLORS.axisY], ["Z", [0, 0, 1], COLORS.axisZ]]
      .forEach(([name, direction, color]) => {
        const end = origin.clone().addScaledVector(new THREE.Vector3(...direction), length);
        const axis = new THREE.ArrowHelper(
          new THREE.Vector3(...direction), origin, length, color, length * 0.12, length * 0.05,
        );
        // Drawn over the model: the origin is often a building corner.
        for (const part of [axis.line, axis.cone]) {
          part.material.depthTest = false;
          part.renderOrder = 5;
        }
        group.add(axis);
        const label = axisLabel(name, color);
        label.position.copy(end).addScaledVector(new THREE.Vector3(...direction), length * 0.08);
        label.scale.setScalar(length * 0.12);
        group.add(label);
      });
    const figure = stickFigure();
    // In front of the model's south-west corner, facing the default view.
    const gap = Math.max(1.5, size * 0.04);
    figure.position.set(min[0] - gap - offset[0], min[1] - gap - offset[1], origin.z);
    figure.rotation.z = Math.atan2(-0.9, 1.3);
    group.add(figure);
    return group;
  }

  // Drawn in its own x (width) / z (height) plane, feet at z = 0.
  function stickFigure() {
    const h = FIGURE_HEIGHT_M;
    const head = h * 0.065;
    const neck = h - 2 * head;
    const hip = h * 0.5;
    const shoulder = h * 0.81;
    const points = [
      [0, neck, 0, hip], // body
      [0, hip, -h * 0.1, 0], [0, hip, h * 0.1, 0], // legs
      [0, shoulder, -h * 0.17, h * 0.55], [0, shoulder, h * 0.17, h * 0.55], // arms
    ];
    const ring = 16;
    for (let i = 0; i < ring; i += 1) {
      const a = (i / ring) * Math.PI * 2;
      const b = ((i + 1) / ring) * Math.PI * 2;
      points.push([
        Math.cos(a) * head, h - head + Math.sin(a) * head,
        Math.cos(b) * head, h - head + Math.sin(b) * head,
      ]);
    }
    const positions = points.flatMap(([x1, z1, x2, z2]) => [x1, 0, z1, x2, 0, z2]);
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
    const figure = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({ color: COLORS.figure }));
    figure.name = "scale-figure";
    return figure;
  }

  function axisLabel(text, color) {
    const canvas = document.createElement("canvas");
    canvas.width = 64;
    canvas.height = 64;
    const context = canvas.getContext("2d");
    context.font = "bold 44px sans-serif";
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.fillStyle = `#${color.toString(16).padStart(6, "0")}`;
    context.fillText(text, 32, 34);
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: texture, depthTest: false }));
    sprite.renderOrder = 5;
    return sprite;
  }

  function matches(record, node) {
    if (!node) return false;
    if (node.kind === "unassigned_spaces") return record.story === UNASSIGNED;
    if (node.type === "BuildingStory") return record.story === node.handle;
    if (node.type === "Space") return record.space === node.handle;
    if (node.type === "Surface") return record.surface === node.handle;
    if (node.type === "SubSurface") return record.handle === node.handle;
    return false;
  }

  function applyHighlight() {
    if (!three) return;
    const selected = new Set(records.filter((record) => matches(record, highlighted)));
    for (const layer of layers) {
      const ordered = selected.size
        ? [...layer.records.filter((r) => selected.has(r)), ...layer.records.filter((r) => !selected.has(r))]
        : layer.records;
      const index = [];
      let selectedCount = 0;
      for (const record of ordered) {
        for (const triangle of record.triangles) {
          index.push(...triangle);
          if (selected.has(record)) selectedCount += 1;
        }
      }
      const geometry = layer.mesh.geometry;
      geometry.setIndex(index);
      geometry.clearGroups();
      if (selected.size) {
        if (selectedCount) geometry.addGroup(0, selectedCount * 3, 1);
        geometry.addGroup(selectedCount * 3, index.length - selectedCount * 3, 2);
      } else {
        geometry.addGroup(0, index.length, 0);
      }
    }
    if (highlightEdges) {
      three.scene.remove(highlightEdges);
      highlightEdges.geometry.dispose();
      highlightEdges.material.dispose();
      highlightEdges = undefined;
    }
    if (selected.size) {
      const positions = [...selected].flatMap((record) => record.edges);
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
      highlightEdges = new THREE.LineSegments(
        geometry, new THREE.LineBasicMaterial({ color: COLORS.highlightEdge }),
      );
      highlightEdges.renderOrder = 3;
      three.scene.add(highlightEdges);
    }
    root.dataset.highlight = highlighted && selected.size
      ? `${highlighted.type || highlighted.kind}:${highlighted.id}` : "";
    root.dataset.highlightCount = String(selected.size);
    applyClipping();
    attachGizmo();
    updateMoveControls();
  }

  // Clipping is per material, so the section-box outline and the move gizmo
  // are never cut. Two sources: "Hide stories above" (a plan cut just below
  // the top of the selected item's story, which also drops the next story's
  // coplanar floor) and the section box.
  function clippingPlanes() {
    const planes = [];
    root.dataset.cut = "";
    if (cutAbove) {
      const selected = records.filter((record) => matches(record, highlighted));
      const stories = new Set(selected.map((record) => record.story));
      let top = -Infinity;
      for (const record of records) {
        if (!stories.has(record.story)) continue;
        for (let i = 2; i < record.edges.length; i += 3) top = Math.max(top, record.edges[i]);
      }
      if (Number.isFinite(top)) {
        planes.push(new THREE.Plane(new THREE.Vector3(0, 0, -1), top - 0.01));
        root.dataset.cut = String(top);
      }
    }
    if (sectionOn && sectionBox) {
      AXES.forEach((axis, i) => {
        const normal = [0, 0, 0];
        normal[i] = 1;
        planes.push(new THREE.Plane(new THREE.Vector3(...normal), -(sectionBox.min[i] - offset[i])));
        normal[i] = -1;
        planes.push(new THREE.Plane(new THREE.Vector3(...normal), sectionBox.max[i] - offset[i]));
      });
    }
    return planes;
  }

  function applyClipping() {
    if (!three) return;
    const planes = clippingPlanes();
    const materials = [
      ...layers.flatMap((layer) => layer.materials),
      three.edges?.material,
      highlightEdges?.material,
    ].filter(Boolean);
    for (const material of materials) material.clippingPlanes = planes;
    three.clipping = planes;
    if (boxHelper) {
      three.scene.remove(boxHelper);
      boxHelper.geometry.dispose();
      boxHelper.material.dispose();
      boxHelper = undefined;
    }
    if (sectionOn && sectionBox) {
      boxHelper = new THREE.Box3Helper(new THREE.Box3(
        new THREE.Vector3(...sectionBox.min.map((value, i) => value - offset[i])),
        new THREE.Vector3(...sectionBox.max.map((value, i) => value - offset[i])),
      ), COLORS.sectionBox);
      three.scene.add(boxHelper);
    }
    root.dataset.clipPlanes = String(planes.length);
    root.dataset.sectionBox = sectionOn && sectionBox
      ? [...sectionBox.min, ...sectionBox.max].map((value) => value.toFixed(2)).join(",") : "";
    render();
  }

  // Building-frame bounds of the selection (or the whole model), with margin.
  function selectionBox() {
    const selected = records.filter((record) => matches(record, highlighted));
    const source = selected.length ? selected : records;
    const min = [Infinity, Infinity, Infinity];
    const max = [-Infinity, -Infinity, -Infinity];
    for (const record of source) {
      for (let i = 0; i < record.edges.length; i += 1) {
        const axis = i % 3;
        min[axis] = Math.min(min[axis], record.edges[i] + offset[axis]);
        max[axis] = Math.max(max[axis], record.edges[i] + offset[axis]);
      }
    }
    if (!Number.isFinite(min[0])) return null;
    return {
      min: min.map((value) => value - SECTION_MARGIN_M),
      max: max.map((value) => value + SECTION_MARGIN_M),
    };
  }

  function syncRanges() {
    if (!bounds) return;
    for (const range of root.querySelectorAll(".model-viewer-section-ranges input")) {
      const i = AXES.indexOf(range.dataset.axis);
      const low = bounds.min.getComponent(i) + offset[i] - 2 * SECTION_MARGIN_M;
      const high = bounds.max.getComponent(i) + offset[i] + 2 * SECTION_MARGIN_M;
      range.min = String(low);
      range.max = String(high);
      const value = sectionBox
        ? sectionBox[range.dataset.end][i]
        : range.dataset.end === "min" ? low : high;
      range.value = String(value);
      range.setAttribute("aria-valuetext", formatLength(value));
    }
  }

  function selectedSpace() {
    if (highlighted?.type !== "Space") return null;
    return records.some((record) => record.space === highlighted.handle) ? highlighted : null;
  }

  function updateMoveControls() {
    const space = selectedSpace();
    for (const control of root.querySelectorAll(".model-viewer-move [data-needs-space]")) {
      control.disabled = !space || moving;
    }
    root.querySelector(".model-viewer-move-toggle")?.setAttribute("aria-pressed", String(moveOn));
    const hint = root.querySelector(".model-viewer-move-hint");
    if (hint) hint.hidden = Boolean(space);
    root.dataset.moveMode = moveOn && space ? "on" : "";
  }

  function disposePreview() {
    if (!preview) return;
    preview.parent?.remove(preview);
    preview.geometry.dispose();
    preview.material.dispose();
    preview = undefined;
  }

  // The gizmo drags an empty proxy at the selected Space's centre; a preview
  // outline rides on it, and the model changes only when the drag ends.
  function attachGizmo() {
    if (!three) return;
    const space = editable && moveOn && !moving ? selectedSpace() : null;
    if (!space) {
      if (transform) {
        transform.detach();
        transform.getHelper().visible = false;
      }
      render();
      return;
    }
    if (!transform) {
      proxy = new THREE.Object3D();
      transform = new TransformControls(three.camera, three.renderer.domElement);
      transform.addEventListener("change", render);
      transform.addEventListener("dragging-changed", (event) => {
        three.controls.enabled = !event.value;
        if (event.value) beginDrag();
        else void endDrag();
      });
      transform.addEventListener("objectChange", () => {
        if (!dragStart) return;
        const delta = proxy.position.clone().sub(dragStart);
        status(tf("viewer.move_delta", {
          x: toDisplay(delta.x).toFixed(2),
          y: toDisplay(delta.y).toFixed(2),
          z: toDisplay(delta.z).toFixed(2),
          unit: unitLabel(),
        }));
      });
    }
    const helper = transform.getHelper();
    if (!helper.parent) three.scene.add(helper);
    if (!proxy.parent) three.scene.add(proxy);
    const box = new THREE.Box3();
    for (const record of records) {
      if (record.space !== space.handle) continue;
      for (let i = 0; i < record.edges.length; i += 3) {
        box.expandByPoint(new THREE.Vector3(record.edges[i], record.edges[i + 1], record.edges[i + 2]));
      }
    }
    proxy.position.copy(box.getCenter(new THREE.Vector3()));
    proxy.updateMatrixWorld(true);
    transform.translationSnap = snapMetres() || null;
    transform.attach(proxy);
    helper.visible = true;
    render();
  }

  function beginDrag() {
    const space = selectedSpace();
    if (!space) return;
    dragStart = proxy.position.clone();
    const positions = records
      .filter((record) => record.space === space.handle)
      .flatMap((record) => record.edges)
      .map((value, i) => value - dragStart.getComponent(i % 3));
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
    preview = new THREE.LineSegments(
      geometry, new THREE.LineBasicMaterial({ color: COLORS.highlightEdge, depthTest: false }),
    );
    preview.renderOrder = 4;
    proxy.add(preview);
  }

  async function endDrag() {
    if (!dragStart) return;
    const delta = proxy.position.clone().sub(dragStart);
    dragStart = undefined;
    disposePreview();
    status("");
    const metres = [delta.x, delta.y, delta.z].map((value) => Math.round(value * 1000) / 1000);
    if (metres.every((value) => value === 0)) {
      attachGizmo();
      return;
    }
    await commitMove(metres);
  }

  async function commitMove(delta) {
    if (!editable) return false;
    const space = selectedSpace();
    if (!space || moving) return false;
    moving = true;
    updateMoveControls();
    attachGizmo();
    try {
      await onMove?.({ handle: space.handle, name: space.name, delta });
      return true;
    } catch (error) {
      status(error.message);
      return false;
    } finally {
      moving = false;
      updateMoveControls();
      attachGizmo();
    }
  }

  function frame(mode) {
    if (!three || !bounds) return;
    let box = bounds;
    if (mode === "selection") {
      const selected = records.filter((record) => matches(record, highlighted));
      if (selected.length) {
        box = new THREE.Box3();
        for (const record of selected) {
          const positions = record.edges;
          for (let i = 0; i < positions.length; i += 3) {
            box.expandByPoint(new THREE.Vector3(positions[i], positions[i + 1], positions[i + 2]));
          }
        }
      }
    }
    const center = box.getCenter(new THREE.Vector3());
    const radius = Math.max(box.getSize(new THREE.Vector3()).length() / 2, 1);
    const distance = radius / Math.sin((three.camera.fov * Math.PI) / 360) * 1.1;
    const direction = mode === "top"
      ? new THREE.Vector3(0, -0.0001, 1)
      : mode === "selection"
        ? three.camera.position.clone().sub(three.controls.target).normalize()
        : new THREE.Vector3(-0.9, -1.3, 1).normalize();
    three.controls.target.copy(center);
    three.camera.position.copy(center).addScaledVector(direction, distance);
    three.camera.near = Math.max(distance / 1000, 0.01);
    three.camera.far = distance * 20 + radius * 4;
    three.camera.updateProjectionMatrix();
    three.controls.update();
    render();
  }

  function pickAt(event) {
    if (!three || !layers.length) return null;
    const rect = three.renderer.domElement.getBoundingClientRect();
    const pointer = new THREE.Vector2(
      ((event.clientX - rect.left) / rect.width) * 2 - 1,
      -((event.clientY - rect.top) / rect.height) * 2 + 1,
    );
    // The camera's world matrix is otherwise refreshed only when a frame
    // renders, so a click right after a view change would cast from the old view.
    three.camera.updateMatrixWorld();
    const raycaster = new THREE.Raycaster();
    raycaster.setFromCamera(pointer, three.camera);
    const planes = three.clipping || [];
    const hit = raycaster.intersectObjects(layers.map((layer) => layer.pick), false)
      .find((candidate) => planes.every((plane) => plane.distanceToPoint(candidate.point) >= 0));
    if (!hit?.face) return null;
    const layer = layers.find((candidate) => candidate.pick === hit.object);
    return records[layer.owner[hit.face.a]] || null;
  }

  function pathFor(record) {
    if (pickLevel === "story") return [record.story];
    if (pickLevel === "space") return [record.story, record.space];
    return record.type === "SubSurface"
      ? [record.story, record.space, record.surface, record.handle]
      : [record.story, record.space, record.handle];
  }

  function labelFor(record) {
    if (pickLevel === "story") return record.storyName || t("tree.unassigned_spaces");
    if (pickLevel === "space") return record.spaceName;
    return record.name;
  }

  function bindPointer(canvas) {
    let down = null;
    const hover = root.querySelector(".model-viewer-hover");
    canvas.addEventListener("pointerdown", (event) => {
      // A press on the move gizmo is a drag, never a pick.
      down = event.button === 0 && !transform?.axis ? [event.clientX, event.clientY] : null;
    });
    canvas.addEventListener("pointerup", (event) => {
      if (!down || Math.hypot(event.clientX - down[0], event.clientY - down[1]) > 4) return;
      down = null;
      const record = pickAt(event);
      if (record) void onPick?.(pathFor(record));
    });
    canvas.addEventListener("pointermove", (event) => {
      if (event.buttons || transform?.dragging) {
        hover.hidden = true;
        return;
      }
      if (hoverQueued) return;
      hoverQueued = requestAnimationFrame(() => {
        hoverQueued = null;
        const record = pickAt(event);
        hover.hidden = !record;
        if (!record) return;
        const rect = canvas.getBoundingClientRect();
        hover.textContent = labelFor(record);
        hover.style.left = `${event.clientX - rect.left + 12}px`;
        hover.style.top = `${event.clientY - rect.top + 12}px`;
      });
    });
    canvas.addEventListener("pointerleave", () => { hover.hidden = true; });
  }

  async function refresh() {
    const current = ++request;
    const sessionId = state.sessionId;
    shell();
    root.dataset.state = "loading";
    if (!sessionId) {
      status(t("tree.no_model"));
      return;
    }
    if (!webglAvailable()) {
      status(t("viewer.no_webgl"));
      return;
    }
    status(t("viewer.loading"));
    try {
      const [geometry] = await Promise.all([
        api(`/api/models/${sessionId}/geometry`),
        loadLibrary(),
      ]);
      if (current !== request || sessionId !== state.sessionId) return;
      const firstMount = !three || mountedSession !== sessionId;
      mountRenderer();
      buildScene(geometry.stories);
      mountedSession = sessionId;
      syncRanges();
      status(records.length ? "" : t("viewer.empty"));
      applyHighlight();
      if (firstMount) frame("iso");
      render();
      root.dataset.state = "ready";
    } catch (error) {
      if (current === request) status(error.message);
    }
  }

  function highlight(node) {
    highlighted = node && node.id ? node : null;
    applyHighlight();
  }

  return { refresh, clear, highlight };
}
