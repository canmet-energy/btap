"use strict";

// Interactive 3D view of the model's Space geometry, linked to the Building
// tree: a click selects a story, space or surface and reveals it in the tree;
// selecting in the tree highlights the matching geometry here. three.js is
// vendored and imported lazily, the first time the view opens.

const THREE_DIR = "./vendor/three-0.188.0";
const UNASSIGNED = "unassigned-spaces";
const OPENING_OFFSET_M = 0.02;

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

export function createModelViewer({ state, root, api, t, tf, onPick }) {
  let THREE;
  let OrbitControls;
  let three;
  let request = 0;
  let mountedSession;
  let pickLevel = "space";
  let cutAbove = false;
  let highlighted = null;
  let records = [];
  let layers = [];
  let highlightEdges;
  let bounds;
  let offset = [0, 0, 0];
  let renderQueued = false;
  let hoverQueued = null;

  async function loadLibrary() {
    if (THREE) return;
    const [core, controls] = await Promise.all([
      import(`${THREE_DIR}/three.module.js`),
      import(`${THREE_DIR}/OrbitControls.js`),
    ]);
    THREE = core;
    OrbitControls = controls.OrbitControls;
  }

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
      applyCut();
    });
    const cutText = document.createElement("span");
    cutText.dataset.labelKey = "viewer.cut_above";
    cutText.textContent = t("viewer.cut_above");
    cutLabel.append(cut, cutText);
    toolbar.append(
      levelLabel,
      cutLabel,
      button("viewer.reset", () => frame("iso")),
      button("viewer.top", () => frame("top")),
      button("viewer.fit", () => frame("selection")),
    );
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
    root.append(heading, help, toolbar, message, stage);
  }

  function disposeScene() {
    if (!three) return;
    for (const layer of layers) {
      layer.mesh.geometry.dispose();
      for (const material of layer.materials) material.dispose();
    }
    three.edges?.geometry.dispose();
    three.edges?.material.dispose();
    highlightEdges?.geometry.dispose();
    highlightEdges?.material.dispose();
    three.scene.clear();
    layers = [];
    records = [];
    highlightEdges = undefined;
  }

  function clear() {
    request += 1;
    mountedSession = undefined;
    highlighted = null;
    disposeScene();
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
      if (three) three.renderer.render(three.scene, three.camera);
    });
  }

  function mountRenderer() {
    if (three) return;
    const stage = root.querySelector(".model-viewer-stage");
    const renderer = new THREE.WebGLRenderer({ antialias: true });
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
    const surfaceLayer = { positions: [], colors: [], triangles: [], opacity: 1 };
    const openingLayer = { positions: [], colors: [], triangles: [], opacity: 0.6 };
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

    for (const source of [surfaceLayer, openingLayer]) {
      if (!source.triangles.length) continue;
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position", new THREE.Float32BufferAttribute(source.positions, 3));
      geometry.setAttribute("color", new THREE.Float32BufferAttribute(source.colors, 3));
      geometry.computeVertexNormals();
      const translucent = source.opacity < 1;
      const common = { vertexColors: true, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 };
      const materials = [
        new THREE.MeshLambertMaterial({ ...common, transparent: translucent, opacity: source.opacity, depthWrite: !translucent }),
        new THREE.MeshLambertMaterial({ ...common, emissive: 0xff7a00, emissiveIntensity: 0.45 }),
        new THREE.MeshLambertMaterial({ ...common, transparent: true, opacity: 0.12, depthWrite: false }),
      ];
      const mesh = new THREE.Mesh(geometry, materials);
      mesh.renderOrder = translucent ? 2 : 1;
      const layer = { mesh, materials, records: source.triangles, owners: new Int32Array(0) };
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
      const owners = [];
      let selectedCount = 0;
      for (const record of ordered) {
        for (const triangle of record.triangles) {
          index.push(...triangle);
          owners.push(record.index);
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
      layer.owners = Int32Array.from(owners);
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
    applyCut();
  }

  // Section cut: hide everything above the top of the selected item's story,
  // so interior spaces on that story can be seen.
  function applyCut() {
    if (!three) return;
    const selected = records.filter((record) => matches(record, highlighted));
    const stories = new Set(selected.map((record) => record.story));
    let top = -Infinity;
    for (const record of records) {
      if (!stories.has(record.story)) continue;
      for (let i = 2; i < record.edges.length; i += 3) top = Math.max(top, record.edges[i]);
    }
    three.renderer.clippingPlanes = cutAbove && Number.isFinite(top)
      // Just below the story's top: a plan cut that also drops the next story's coplanar floor.
      ? [new THREE.Plane(new THREE.Vector3(0, 0, -1), top - 0.01)]
      : [];
    root.dataset.cut = three.renderer.clippingPlanes.length ? String(top) : "";
    render();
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
    const raycaster = new THREE.Raycaster();
    raycaster.setFromCamera(pointer, three.camera);
    const planes = three.renderer.clippingPlanes;
    const hit = raycaster.intersectObjects(layers.map((layer) => layer.mesh), false)
      .find((candidate) => planes.every((plane) => plane.distanceToPoint(candidate.point) >= 0));
    if (!hit || hit.faceIndex === undefined) return null;
    const layer = layers.find((candidate) => candidate.mesh === hit.object);
    return records[layer.owners[hit.faceIndex]] || null;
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
      down = event.button === 0 ? [event.clientX, event.clientY] : null;
    });
    canvas.addEventListener("pointerup", (event) => {
      if (!down || Math.hypot(event.clientX - down[0], event.clientY - down[1]) > 4) return;
      down = null;
      const record = pickAt(event);
      if (record) void onPick?.(pathFor(record));
    });
    canvas.addEventListener("pointermove", (event) => {
      if (event.buttons) {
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
      records.forEach((record, index) => { record.index = index; });
      mountedSession = sessionId;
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
