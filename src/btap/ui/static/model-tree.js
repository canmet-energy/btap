"use strict";

// The Building tree: Building -> stories -> spaces -> surfaces -> sub-surfaces,
// after eQUEST's component tree and EnergyPro's Building Tree. It follows the
// WAI-ARIA tree pattern (roving tabindex, arrow-key navigation, lazy children)
// and opens the selected object's form in the inspector.

const ICONS = {
  building: '<rect x="3" y="2" width="10" height="12" rx="1"/><path d="M6 5h1M9 5h1M6 8h1M9 8h1M7 14v-3h2v3"/>',
  story: '<path d="M2 5h12M2 8.5h12M2 12h12"/>',
  space: '<rect x="2.5" y="2.5" width="11" height="11" rx="1"/>',
  wall: '<rect x="2" y="3" width="12" height="10"/><path d="M2 6.5h12M2 10h12M6 3v3.5M10 6.5V10M6 10v3"/>',
  roof: '<path d="M1.5 9 8 3l6.5 6M3.5 8v5h9V8"/>',
  floor: '<path d="M4 6h10l-2 5H2z"/>',
  window: '<rect x="3" y="2.5" width="10" height="11"/><path d="M8 2.5v11M3 8h10"/>',
  door: '<rect x="4" y="2" width="8" height="12"/><path d="M10 8.5h.01"/>',
  folder: '<path d="M2 4.5h4l1.5 1.5H14v7H2z"/>',
  other: '<circle cx="8" cy="8" r="4.5"/>',
};

function iconKind(node) {
  if (node.kind === "unassigned_spaces") return "folder";
  if (node.type === "Building") return "building";
  if (node.type === "BuildingStory") return "story";
  if (node.type === "Space") return "space";
  const surface = node.surface_type || "";
  if (node.type === "Surface") {
    if (surface === "Wall") return "wall";
    if (surface === "RoofCeiling") return "roof";
    if (surface === "Floor") return "floor";
  }
  if (node.type === "SubSurface") return /Door/.test(surface) ? "door" : "window";
  return "other";
}

export function createModelTree({
  state, byId, api, t, tf, typeLabel, openBrowserObject, onSelect,
}) {
  const expanded = new Set();
  let selectedId = null;
  let request = 0;
  let pending = Promise.resolve();
  let metaSequence = 0;

  const root = () => byId("model-tree-card");
  const treeElement = () => root().querySelector("[role=tree]");

  function area(m2) {
    if (m2 === null || m2 === undefined) return null;
    const ip = state.unitSystem === "IP";
    const value = ip ? m2 * 10.763910416709722 : m2;
    const formatted = value.toLocaleString(undefined, { maximumFractionDigits: 1 });
    return `${formatted} ${ip ? "ft²" : "m²"}`;
  }

  function nodeLabel(node) {
    if (node.kind === "unassigned_spaces") return t("tree.unassigned_spaces");
    if (node.kind === "missing_building") return t("tree.missing_building");
    return node.name;
  }

  function nodeDetails(node) {
    const meta = [];
    const tip = [`${node.type ? typeLabel(node.type) : t("tree.folder")}: ${nodeLabel(node)}`];
    const floor = area(node.floor_area_m2);
    if (floor) tip.push(tf("tree.floor_area", { area: floor }));
    const gross = area(node.area_m2);
    if (gross) tip.push(tf("tree.gross_area", { area: gross }));
    if (node.surface_type) meta.push(node.surface_type);
    if (node.multiplier > 1) {
      meta.push(`×${node.multiplier}`);
      tip.push(tf("tree.multiplier", { count: String(node.multiplier) }));
    }
    if (node.type === "Space") {
      if (node.thermal_zone) {
        meta.push(node.thermal_zone.name);
        tip.push(tf("tree.zone", { name: node.thermal_zone.name }));
      } else {
        tip.push(t("tree.no_zone"));
      }
    }
    return { meta: meta.join(" · "), tip: tip.join("\n") };
  }

  function makeItem(node, level, position, size) {
    const item = document.createElement("li");
    item.setAttribute("role", "treeitem");
    item.setAttribute("aria-level", String(level));
    item.setAttribute("aria-posinset", String(position));
    item.setAttribute("aria-setsize", String(size));
    item.setAttribute("aria-selected", String(node.id === selectedId));
    item.tabIndex = -1;
    item.dataset.nodeId = node.id;
    if (node.handle) item.dataset.handle = node.handle;
    if (node.type) item.dataset.objectType = node.type;
    if (node.kind) item.dataset.kind = node.kind;
    item.node = node;
    if (node.child_count > 0) item.setAttribute("aria-expanded", "false");

    const row = document.createElement("div");
    row.className = "model-tree-row";
    row.style.setProperty("--tree-level", String(level - 1));
    const toggle = document.createElement("span");
    toggle.className = "model-tree-toggle";
    toggle.setAttribute("aria-hidden", "true");
    const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    icon.setAttribute("viewBox", "0 0 16 16");
    icon.setAttribute("aria-hidden", "true");
    icon.classList.add("model-tree-icon", `model-tree-icon--${iconKind(node)}`);
    icon.innerHTML = ICONS[iconKind(node)];
    const label = document.createElement("span");
    label.className = "model-tree-label";
    label.textContent = nodeLabel(node);
    const { meta, tip } = nodeDetails(node);
    item.setAttribute("aria-label", nodeLabel(node));
    row.title = tip;
    row.append(toggle, icon, label);
    if (meta) {
      const extra = document.createElement("span");
      extra.className = "model-tree-meta";
      extra.id = `model-tree-meta-${++metaSequence}`;
      extra.textContent = meta;
      item.setAttribute("aria-describedby", extra.id);
      row.append(extra);
    }
    item.append(row);
    return item;
  }

  function makeMore(parentId, level, nextOffset, remaining) {
    const item = document.createElement("li");
    item.setAttribute("role", "treeitem");
    item.setAttribute("aria-level", String(level));
    item.tabIndex = -1;
    item.className = "model-tree-more";
    item.dataset.moreFor = parentId;
    item.dataset.nextOffset = String(nextOffset);
    const row = document.createElement("div");
    row.className = "model-tree-row";
    row.style.setProperty("--tree-level", String(level - 1));
    row.textContent = tf("tree.load_more", { count: String(remaining) });
    item.setAttribute("aria-label", row.textContent);
    item.append(row);
    return item;
  }

  async function fetchPage(nodeId, offset) {
    const query = new URLSearchParams({ node: nodeId, offset: String(offset) });
    return api(`/api/models/${state.sessionId}/tree?${query.toString()}`);
  }

  function appendPage(group, page, level, parentId) {
    group.querySelector(":scope > .model-tree-more")?.remove();
    page.items.forEach((node, index) => {
      group.append(makeItem(node, level, page.offset + index + 1, page.total));
    });
    if (page.next_offset !== null) {
      group.append(makeMore(parentId, level, page.next_offset, page.total - page.next_offset));
    }
  }

  async function expand(item, { restoring = false } = {}) {
    if (item.getAttribute("aria-expanded") === null) return;
    expanded.add(item.dataset.nodeId);
    item.setAttribute("aria-expanded", "true");
    let group = item.querySelector(":scope > [role=group]");
    if (group) {
      group.hidden = false;
      return;
    }
    group = document.createElement("ul");
    group.setAttribute("role", "group");
    item.append(group);
    const page = await fetchPage(item.dataset.nodeId, 0);
    if (!item.isConnected) return;
    appendPage(group, page, Number(item.getAttribute("aria-level")) + 1, item.dataset.nodeId);
    if (restoring) await restoreExpanded(group);
  }

  function collapse(item) {
    expanded.delete(item.dataset.nodeId);
    if (item.getAttribute("aria-expanded") === null) return;
    item.setAttribute("aria-expanded", "false");
    const group = item.querySelector(":scope > [role=group]");
    if (group) group.hidden = true;
  }

  async function restoreExpanded(container) {
    for (const child of container.querySelectorAll(":scope > [role=treeitem]")) {
      if (expanded.has(child.dataset.nodeId)) await expand(child, { restoring: true });
    }
  }

  async function loadMore(more) {
    const group = more.parentElement;
    const parentId = more.dataset.moreFor;
    const level = Number(more.getAttribute("aria-level"));
    const offset = Number(more.dataset.nextOffset);
    const page = await fetchPage(parentId, offset);
    if (!group.isConnected) return;
    const firstNew = page.items[0]?.id;
    appendPage(group, page, level, parentId);
    const focusTarget = firstNew
      ? group.querySelector(`:scope > [data-node-id="${CSS.escape(firstNew)}"]`)
      : null;
    if (focusTarget) focus(focusTarget);
  }

  function visibleItems() {
    return [...treeElement().querySelectorAll("[role=treeitem]")]
      .filter((item) => !item.parentElement.closest("[role=group][hidden]"));
  }

  function focus(item) {
    for (const other of treeElement().querySelectorAll("[role=treeitem][tabindex='0']")) {
      other.tabIndex = -1;
    }
    item.tabIndex = 0;
    item.focus();
  }

  function select(item) {
    if (item.classList.contains("model-tree-more")) {
      void loadMore(item).catch(report);
      return;
    }
    selectedId = item.dataset.nodeId;
    for (const other of treeElement().querySelectorAll("[aria-selected=true]")) {
      other.setAttribute("aria-selected", "false");
    }
    item.setAttribute("aria-selected", "true");
    focus(item);
    const { node } = item;
    onSelect?.(node);
    if (node?.handle && state.catalog?.objects[node.type]) {
      void openBrowserObject(node.type, node.handle, node.name, true);
    }
  }

  // Expand each level of ``path`` (node ids below the Building), paging
  // through "Load more" where needed, then select the last node.
  async function reveal(path) {
    // A refresh still in flight would replace whatever this expands.
    let settled;
    do {
      settled = pending;
      await settled;
    } while (settled !== pending);
    if (!treeElement()?.querySelector("[role=treeitem]")) await refresh();
    let item = treeElement().querySelector(":scope > [role=treeitem]");
    for (const id of path) {
      if (!item) return false;
      await expand(item);
      const group = item.querySelector(":scope > [role=group]");
      let child = group?.querySelector(`:scope > [data-node-id="${CSS.escape(id)}"]`);
      while (!child) {
        const more = group?.querySelector(":scope > .model-tree-more");
        if (!more) return false;
        await loadMore(more);
        child = group.querySelector(`:scope > [data-node-id="${CSS.escape(id)}"]`);
      }
      item = child;
    }
    select(item);
    item.querySelector(":scope > .model-tree-row")?.scrollIntoView({ block: "nearest" });
    return true;
  }

  function report(error) {
    const status = root().querySelector(".model-tree-status");
    if (status) status.textContent = error.message;
  }

  function onKeyDown(event) {
    const item = event.target.closest("[role=treeitem]");
    if (!item) return;
    const items = visibleItems();
    const index = items.indexOf(item);
    const hasChildren = item.getAttribute("aria-expanded") !== null;
    const isOpen = item.getAttribute("aria-expanded") === "true";
    let handled = true;
    switch (event.key) {
      case "ArrowDown":
        if (items[index + 1]) focus(items[index + 1]);
        break;
      case "ArrowUp":
        if (index > 0) focus(items[index - 1]);
        break;
      case "Home":
        focus(items[0]);
        break;
      case "End":
        focus(items[items.length - 1]);
        break;
      case "ArrowRight":
        if (hasChildren && !isOpen) void expand(item).catch(report);
        else if (isOpen) {
          const first = item.querySelector(":scope > [role=group] > [role=treeitem]");
          if (first) focus(first);
        }
        break;
      case "ArrowLeft":
        if (isOpen) collapse(item);
        else {
          const parent = item.parentElement.closest("[role=treeitem]");
          if (parent) focus(parent);
        }
        break;
      case "Enter":
      case " ":
        select(item);
        break;
      case "*":
        for (const sibling of item.parentElement.querySelectorAll(":scope > [role=treeitem]")) {
          void expand(sibling).catch(report);
        }
        break;
      default:
        handled = false;
    }
    if (handled) event.preventDefault();
  }

  function onClick(event) {
    const item = event.target.closest("[role=treeitem]");
    if (!item) return;
    event.stopPropagation();
    if (event.target.closest(".model-tree-toggle")) {
      if (item.getAttribute("aria-expanded") === "true") collapse(item);
      else void expand(item).catch(report);
      focus(item);
      return;
    }
    select(item);
  }

  function onDoubleClick(event) {
    const item = event.target.closest("[role=treeitem]");
    if (!item || item.getAttribute("aria-expanded") === null) return;
    if (item.getAttribute("aria-expanded") === "true") collapse(item);
    else void expand(item).catch(report);
  }

  // EnergyPro's "Show Rooms": open every level down to the spaces.
  async function showSpaces() {
    const opens = (item) => ["Building", "BuildingStory"].includes(item.dataset.objectType)
      || item.dataset.kind === "unassigned_spaces";
    const pending = [...treeElement().querySelectorAll(":scope > [role=treeitem]")];
    while (pending.length) {
      const item = pending.shift();
      if (!opens(item)) continue;
      await expand(item);
      pending.push(...item.querySelectorAll(":scope > [role=group] > [role=treeitem]"));
    }
  }

  function collapseAll() {
    for (const item of treeElement().querySelectorAll("[aria-expanded=true]")) collapse(item);
    const first = treeElement().querySelector("[role=treeitem]");
    if (first) focus(first);
  }

  function shell() {
    const card = root();
    if (card.querySelector("[role=tree]")) {
      labelShell(card);
      return;
    }
    const heading = document.createElement("h2");
    heading.id = "model-tree-title";
    const help = document.createElement("p");
    help.className = "small model-tree-help";
    const toolbar = document.createElement("div");
    toolbar.className = "button-row model-tree-toolbar";
    const showButton = document.createElement("button");
    showButton.type = "button";
    showButton.className = "secondary model-tree-show-spaces";
    showButton.addEventListener("click", () => { void showSpaces().catch(report); });
    const collapseButton = document.createElement("button");
    collapseButton.type = "button";
    collapseButton.className = "secondary model-tree-collapse";
    collapseButton.addEventListener("click", collapseAll);
    toolbar.append(showButton, collapseButton);
    const status = document.createElement("p");
    status.className = "status model-tree-status";
    status.setAttribute("aria-live", "polite");
    const tree = document.createElement("ul");
    tree.className = "model-tree";
    tree.setAttribute("role", "tree");
    tree.setAttribute("aria-labelledby", heading.id);
    tree.addEventListener("keydown", onKeyDown);
    tree.addEventListener("click", onClick);
    tree.addEventListener("dblclick", onDoubleClick);
    card.append(heading, help, toolbar, status, tree);
    labelShell(card);
  }

  function labelShell(card) {
    card.querySelector("#model-tree-title").textContent = t("tree.title");
    card.querySelector(".model-tree-help").textContent = t("tree.help");
    card.querySelector(".model-tree-show-spaces").textContent = t("tree.show_spaces");
    card.querySelector(".model-tree-collapse").textContent = t("tree.collapse_all");
  }

  function refresh() {
    pending = load();
    return pending;
  }

  async function load() {
    const current = ++request;
    const sessionId = state.sessionId;
    shell();
    const tree = treeElement();
    const status = root().querySelector(".model-tree-status");
    const hadFocus = tree.contains(document.activeElement)
      ? document.activeElement.dataset.nodeId : null;
    if (!sessionId) {
      tree.replaceChildren();
      status.textContent = t("tree.no_model");
      return;
    }
    status.textContent = t("tree.loading");
    try {
      const page = await fetchPage("root", 0);
      if (current !== request || sessionId !== state.sessionId) return;
      tree.replaceChildren();
      appendPage(tree, page, 1, "root");
      const building = tree.querySelector(":scope > [role=treeitem]");
      if (building && !expanded.size) expanded.add(building.dataset.nodeId);
      await restoreExpanded(tree);
      if (current !== request) return;
      status.textContent = "";
      const target = (selectedId && tree.querySelector(`[data-node-id="${CSS.escape(selectedId)}"]`))
        || tree.querySelector("[role=treeitem]");
      if (target) {
        target.tabIndex = 0;
        if (hadFocus) target.focus();
      }
    } catch (error) {
      if (current === request) status.textContent = error.message;
    }
  }

  function reset() {
    expanded.clear();
    selectedId = null;
    request += 1;
    treeElement()?.replaceChildren();
  }

  // Mark a node to select on the next refresh (for objects opened elsewhere).
  function setSelected(nodeId) {
    selectedId = nodeId || null;
  }

  return { refresh, reset, reveal, setSelected, showSpaces };
}
