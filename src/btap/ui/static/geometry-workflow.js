const COPY = {
  "workflow.geometry": "Geometry",
  "form.not_available": "Not available",
  "geometry.help": "Read-only projections in metres. Select a surface or subsurface to open its supported properties in Edit.",
  "geometry.no_model": "Load a model to view its geometry.",
  "geometry.loading": "Loading geometry…",
  "geometry.load_error": "Could not load geometry: {error}",
  "geometry.open_error": "Could not open the object: {error}",
  "geometry.story": "Building story",
  "geometry.all_stories": "All stories",
  "geometry.unassigned_story": "No story assigned",
  "geometry.space": "Space",
  "geometry.all_spaces": "All spaces",
  "geometry.boundary": "Outside boundary",
  "geometry.all_boundaries": "All boundaries",
  "geometry.projection": "Projection",
  "geometry.plan": "Plan (X–Y)",
  "geometry.elevation_x": "Elevation (X–Z)",
  "geometry.elevation_y": "Elevation (Y–Z)",
  "geometry.axonometric": "Axonometric",
  "geometry.counts": "Spaces: {spaces} · Surfaces: {surfaces} · Subsurfaces: {subsurfaces}",
  "geometry.empty": "No spaces to display.",
  "geometry.no_projection": "No drawable surfaces match these filters.",
  "geometry.legend": "Dashed outlines show subsurfaces. All listed objects can also be opened with the buttons below.",
  "geometry.objects": "Surfaces and subsurfaces",
  "geometry.space_metrics": "Floor area: {area} · Volume: {volume}",
  "geometry.gross_area": "Gross area: {area}",
  "geometry.no_surfaces": "No surfaces match these filters in this space.",
};

const SVG_NS = "http://www.w3.org/2000/svg";
const VIEWPORT = { width: 640, height: 360, margin: 20 };
// The third coordinate is depth for painter's order, not a displayed dimension.
const PROJECT = {
  plan: ([x, y, z]) => [x, -y, z],
  elevation_x: ([x, y, z]) => [x, -z, -y],
  elevation_y: ([x, y, z]) => [y, -z, x],
  axonometric: ([x, y, z]) => [(x - y) * Math.sqrt(3) / 2, (x + y) / 2 - z, x + y + z],
};

function element(tag, className = "", text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function svgElement(tag, attributes = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

function optionList(select, entries, value) {
  select.replaceChildren(...entries.map(([key, label]) => new Option(label, key)));
  if (entries.some(([key]) => key === value)) select.value = value;
}

function face(data, type, boundary) {
  const vertices = data.vertices.every((xyz) => xyz.length === 3 && xyz.every(Number.isFinite))
    ? data.vertices
    : [];
  // Sum the oriented triangle vectors about a local origin. Gross area works
  // for concave and sloped faces and does not subtract any openings.
  const normal = [0, 0, 0];
  const origin = vertices[0];
  for (let i = 1; i < vertices.length - 1; i += 1) {
    const [x, y, z] = vertices[i].map((value, j) => value - origin[j]);
    const [u, v, w] = vertices[i + 1].map((value, j) => value - origin[j]);
    normal[0] += y * w - z * v;
    normal[1] += z * u - x * w;
    normal[2] += x * v - y * u;
  }
  const area = Math.hypot(...normal) / 2;
  return {
    key: `${type}:${data.handle}`,
    handle: data.handle,
    name: data.name,
    kind: data.surface_type,
    type,
    boundary,
    area: area > 0 && Number.isFinite(area) ? area : null,
    vertices,
  };
}

function surfaceGroup(surface) {
  const boundary = surface.outside_boundary_condition;
  return {
    surface: face(surface, "Surface", boundary),
    openings: surface.subsurfaces.map((opening) => face(opening, "SubSurface", boundary)),
  };
}

const storyKey = ({ handle }) => handle === null ? "unassigned" : `story:${handle}`;
const filterKey = (value) => `value:${value}`;

function projectFaces(groups, view) {
  const projected = new Map();
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  let origin;
  for (const { surface, openings } of groups) {
    for (const item of [surface, ...openings]) {
      if (item.area === null) continue;
      origin ??= item.vertices[0];
      const points = item.vertices.map((xyz) => PROJECT[view](xyz.map((v, i) => v - origin[i])));
      if (!points.every((point) => point.every(Number.isFinite))) continue;
      let depth = 0;
      for (const [x, y, z] of points) {
        minX = Math.min(minX, x);
        maxX = Math.max(maxX, x);
        minY = Math.min(minY, y);
        maxY = Math.max(maxY, y);
        depth += z / points.length;
      }
      projected.set(item.key, { points, depth });
    }
  }
  if (!projected.size) return projected;
  const { width, height, margin } = VIEWPORT;
  const dx = maxX - minX;
  const dy = maxY - minY;
  const scale = Math.min(
    dx ? (width - 2 * margin) / dx : Infinity,
    dy ? (height - 2 * margin) / dy : Infinity,
  );
  if (!Number.isFinite(scale) || scale <= 0) return new Map();
  const left = (width - dx * scale) / 2;
  const top = (height - dy * scale) / 2;
  for (const projection of projected.values()) {
    projection.points = projection.points.map(([x, y]) => [
      left + (x - minX) * scale, top + (y - minY) * scale,
    ]);
  }
  return projected;
}

function planLayer({ surface }) {
  if (surface.kind === "Floor") return 0;
  return surface.kind === "Wall" ? 2 : 1;
}

export function createGeometryWorkflow({ state, root, api, t, tf, openBrowserObject }) {
  let request = 0;
  let pending;
  let mountedSession;
  let filters = {};
  let selected = null;

  function text(key, values) {
    const translated = values ? tf(key, values) : t(key);
    if (translated && translated !== key) return translated;
    return COPY[key].replace(/\{(\w+)\}/g, (token, name) => values?.[name] ?? token);
  }

  const visible = () => root.isConnected && !root.closest("[hidden]");

  function clear() {
    request += 1;
    pending?.abort();
    pending = undefined;
    mountedSession = undefined;
    filters = {};
    selected = null;
    root.replaceChildren();
  }

  function render(stories, status, active) {
    const format = new Intl.NumberFormat(state.locale, { maximumFractionDigits: 2 });
    const measure = (value, units) => Number.isFinite(value)
      ? `${format.format(value)} ${units}`
      : text("form.not_available");
    const controls = element("div", "geometry-filters");
    const content = element("div", "geometry-content");
    const newFilter = (key, label) => {
      const labelText = text(label);
      const wrapper = element("label", "geometry-filter", labelText);
      const field = element("select");
      field.dataset.geometryFilter = key;
      field.setAttribute("aria-label", labelText);
      wrapper.append(field);
      controls.append(wrapper);
      field.addEventListener("change", () => {
        if (!active()) return;
        filters[key] = field.value;
        update();
      });
      return field;
    };
    const story = newFilter("story", "geometry.story");
    const space = newFilter("space", "geometry.space");
    const boundary = newFilter("boundary", "geometry.boundary");
    const view = newFilter("view", "geometry.projection");
    const first = stories.find((item) => item.spaces.some((room) => room.groups.length))
      || stories.find((item) => item.spaces.length);
    optionList(story, [
      ["all", text("geometry.all_stories")],
      ...stories.map((item) => [
        storyKey(item), item.name || item.handle || text("geometry.unassigned_story"),
      ]),
    ], filters.story ?? (first ? storyKey(first) : "all"));
    optionList(view, Object.keys(PROJECT).map((key) => [key, text(`geometry.${key}`)]), filters.view);
    root.append(controls, content);

    function update() {
      const current = new Map();
      let summary;
      function bind(node, item, highlight) {
        node.dataset.geometryHandle = item.handle;
        node.dataset.objectType = item.type;
        const listeners = current.get(item.key) || [];
        listeners.push(highlight);
        current.set(item.key, listeners);
        node.addEventListener("click", async () => {
          if (!active() || !content.contains(node)) return;
          current.get(selected)?.forEach((mark) => mark(false));
          selected = item.key;
          current.get(selected).forEach((mark) => mark(true));
          status.textContent = summary;
          try {
            await openBrowserObject(item.type, item.handle, item.name, true);
          } catch (error) {
            if (active() && selected === item.key && content.contains(node)) {
              status.textContent = text("geometry.open_error", { error: error.message });
            }
          }
        });
      }

      const rooms = stories
        .filter((item) => story.value === "all" || story.value === storyKey(item))
        .flatMap((item) => item.spaces);
      optionList(space, [
        ["all", text("geometry.all_spaces")],
        ...rooms.map((room) => [filterKey(room.handle), room.name || room.handle]),
      ], filters.space);
      const scopedRooms = rooms.filter((room) => space.value === "all" || space.value === filterKey(room.handle));
      const groups = scopedRooms.flatMap((room) => room.groups);
      const boundaries = [...new Set(groups.map((group) => group.surface.boundary))].sort();
      optionList(boundary, [
        ["all", text("geometry.all_boundaries")],
        ...boundaries.map((value) => [filterKey(value), value]),
      ], filters.boundary);
      filters = { story: story.value, space: space.value, boundary: boundary.value, view: view.value };
      if (!scopedRooms.length) {
        status.textContent = text("geometry.empty");
        selected = null;
        content.replaceChildren();
        return;
      }
      const matches = ({ surface }) => boundary.value === "all" || boundary.value === filterKey(surface.boundary);
      const matching = groups.filter(matches);
      summary = text("geometry.counts", {
        spaces: format.format(scopedRooms.length),
        surfaces: format.format(matching.length),
        subsurfaces: format.format(matching.reduce((count, group) => count + group.openings.length, 0)),
      });
      status.textContent = summary;

      const diagram = element("div", "geometry-diagram");
      const projection = projectFaces(groups, view.value);
      const svg = svgElement("svg", {
        class: "geometry-projection",
        width: "100%",
        viewBox: `0 0 ${VIEWPORT.width} ${VIEWPORT.height}`,
        role: "img",
        "aria-label": text(`geometry.${view.value}`),
      });
      const plan = view.value === "plan";
      matching.sort((a, b) => plan
        ? planLayer(a) - planLayer(b)
        : (projection.get(a.surface.key)?.depth ?? 0) - (projection.get(b.surface.key)?.depth ?? 0));
      const drawing = plan
        ? [...matching.map(({ surface }) => surface), ...matching.flatMap(({ openings }) => openings)]
        : matching.flatMap(({ surface, openings }) => [surface, ...openings]);
      for (const item of drawing) {
        const entry = projection.get(item.key);
        if (!entry) continue;
        const opening = item.type === "SubSurface";
        const outline = plan && !opening && item.kind !== "Floor";
        const stroke = opening ? "#702e77" : "#244959";
        const shape = svgElement("polygon", {
          points: entry.points.map(([x, y]) => `${x},${y}`).join(" "),
          fill: outline ? "none" : opening ? "#cb94d2" : "#a8cedb",
          "fill-opacity": opening ? 0.65 : 0.3,
          "stroke-linejoin": "round",
          "vector-effect": "non-scaling-stroke",
          cursor: "pointer",
        });
        if (opening) shape.setAttribute("stroke-dasharray", "5 2");
        const title = svgElement("title");
        title.textContent = `${item.name || item.handle} · ${item.kind} · ${item.boundary}`;
        shape.append(title);
        bind(shape, item, (marked) => {
          shape.setAttribute("stroke", marked ? "#994300" : stroke);
          shape.setAttribute("stroke-width", marked ? 4 : opening ? 2.5 : 2);
          shape.classList.toggle("geometry-selected", marked);
        });
        svg.append(shape);
      }
      if (svg.childElementCount) {
        diagram.append(svg, element("p", "small geometry-legend", text("geometry.legend")));
      } else {
        diagram.append(element("p", "small", text("geometry.no_projection")));
      }

      const lists = element("section", "geometry-objects");
      lists.append(element("h3", "", text("geometry.objects")));
      function objectRow(item) {
        const row = element("li");
        const button = element("button", "secondary geometry-object", item.name || item.handle);
        button.type = "button";
        bind(button, item, (marked) => button.setAttribute("aria-current", String(marked)));
        const meta = [
          item.kind, item.boundary,
          text("geometry.gross_area", { area: measure(item.area, "m²") }),
        ].filter(Boolean).join(" · ");
        row.append(button, element("p", "small geometry-object-meta", meta));
        return row;
      }
      for (const room of scopedRooms) {
        const section = element("section", "geometry-space");
        section.append(
          element("h4", "", room.name || room.handle),
          element("p", "small geometry-metrics", text("geometry.space_metrics", {
            area: measure(room.floor_area_m2, "m²"), volume: measure(room.volume_m3, "m³"),
          })),
        );
        const list = element("ul", "geometry-object-list");
        for (const { surface, openings } of room.groups.filter(matches)) {
          const row = objectRow(surface);
          if (openings.length) {
            const nested = element("ul", "geometry-object-list");
            nested.append(...openings.map(objectRow));
            row.append(nested);
          }
          list.append(row);
        }
        section.append(list.childElementCount ? list : element("p", "small", text("geometry.no_surfaces")));
        lists.append(section);
      }
      if (!current.has(selected)) selected = null;
      for (const [key, marks] of current) marks.forEach((mark) => mark(key === selected));
      content.replaceChildren(diagram, lists);
    }

    update();
  }

  async function refresh() {
    const sessionId = state.sessionId;
    if (mountedSession !== sessionId || !visible()) clear();
    if (!visible()) return;
    mountedSession = sessionId;
    const generation = ++request;
    pending?.abort();
    pending = undefined;
    const active = () => request === generation && state.sessionId === sessionId && visible();
    const status = element("p", "status geometry-status", text(sessionId ? "geometry.loading" : "geometry.no_model"));
    status.setAttribute("role", "status");
    root.replaceChildren(
      element("h2", "", text("workflow.geometry")),
      element("p", "small", text("geometry.help")),
      status,
    );
    if (!sessionId) return;
    const controller = new AbortController();
    pending = controller;
    try {
      const result = await api(`/api/models/${encodeURIComponent(sessionId)}/geometry`, {
        signal: controller.signal,
      });
      if (active()) {
        render(result.stories.map((story) => ({
          ...story,
          spaces: story.spaces.map((space) => ({
            ...space,
            groups: space.surfaces.map(surfaceGroup),
          })),
        })), status, active);
      }
    } catch (error) {
      if (active()) status.textContent = text("geometry.load_error", { error: error.message });
    } finally {
      if (pending === controller) pending = undefined;
    }
  }

  return { refresh, clear };
}
