export function createHvacDiagramWorkflow({
  state, byId, api, t, tf, toast, openBrowserObject,
}) {
  let pending;

  function cancel() {
    pending?.abort();
    pending = undefined;
  }

  function appendTrustedHvacSvg(container, source, iconDefs) {
    const parser = new DOMParser();
    const svgDocument = parser.parseFromString(source, "image/svg+xml");
    const iconDocument = parser.parseFromString(iconDefs, "image/svg+xml");
    const root = svgDocument.documentElement;
    const definitions = iconDocument.querySelector("defs");
    if (
      root.localName !== "svg"
      || svgDocument.querySelector("parsererror")
      || !definitions
      || iconDocument.querySelector("parsererror")
    ) {
      throw new Error("The HVAC diagram response contains invalid SVG.");
    }
    for (const element of [root, ...root.querySelectorAll("*")]) {
      if (["script", "foreignObject"].includes(element.localName)) {
        throw new Error("The HVAC diagram response contains an unsafe SVG element.");
      }
      for (const attribute of element.attributes) {
        if (/^on/i.test(attribute.name) || attribute.value.includes("url(")) {
          throw new Error("The HVAC diagram response contains an unsafe SVG attribute.");
        }
        if (
          attribute.name === "href"
          && !attribute.value.startsWith("#icon-")
          && !(element.localName === "image" && attribute.value.startsWith("data:image/png;base64,"))
        ) {
          throw new Error("The HVAC diagram response contains an external SVG reference.");
        }
      }
    }
    root.prepend(svgDocument.importNode(definitions, true));
    container.append(document.importNode(root, true));
  }

  function renderHvacDiagrams(result) {
    const content = byId("hvac-diagram-content");
    content.replaceChildren();
    const status = byId("hvac-diagram-status");
    status.textContent = result.empty
      ? t("hvac.diagrams_empty")
      : tf("hvac.diagrams_summary", {
        loops: String(result.loops.length),
        components: String(result.components.length),
      });

    for (const loop of result.loops) {
      const section = document.createElement("section");
      section.className = "hvac-loop-card";
      const heading = document.createElement("h3");
      heading.textContent = loop.label;
      const viewport = document.createElement("div");
      viewport.className = "hvac-loop-diagram";
      appendTrustedHvacSvg(viewport, loop.svg, result.icon_defs);
      section.append(heading, viewport);
      content.append(section);
    }
    if (result.zone_equipment_svg) {
      const section = document.createElement("section");
      section.className = "hvac-loop-card";
      const heading = document.createElement("h3");
      heading.textContent = t("hvac.zone_equipment");
      const viewport = document.createElement("div");
      viewport.className = "hvac-loop-diagram";
      appendTrustedHvacSvg(viewport, result.zone_equipment_svg, result.icon_defs);
      section.append(heading, viewport);
      content.append(section);
    }

    const componentSection = document.createElement("section");
    componentSection.className = "hvac-diagram-components";
    const componentHeading = document.createElement("h3");
    componentHeading.textContent = t("hvac.diagram_components");
    const componentList = document.createElement("ul");
    componentList.id = "hvac-component-list";
    for (const item of result.components) {
      const row = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "hvac-component-link secondary";
      button.dataset.componentHandle = item.handle;
      button.dataset.objectType = item.type;
      const memberships = [item.air_loop, item.plant_loop]
        .filter(Boolean)
        .map((loop) => loop.name);
      const scope = memberships.length
        ? memberships.join(" · ")
        : t("hvac.zone_equipment");
      button.textContent = `${item.type}: ${item.name} · ${scope}`;
      button.setAttribute(
        "aria-label",
        tf("hvac.open_component", { type: item.type, name: item.name, scope }),
      );
      const supported = Boolean(state.catalog?.objects[item.type]);
      button.disabled = !supported;
      if (button.disabled) button.title = t("hvac.component_unsupported");
      button.addEventListener("click", () => {
        if (!supported) return;
        void Promise.resolve()
          .then(() => openBrowserObject(item.type, item.handle, item.name, true))
          .catch((error) => toast(error.message));
      });
      row.append(button);
      componentList.append(row);
    }
    if (!result.components.length) {
      const empty = document.createElement("li");
      empty.textContent = t("hvac.components_empty");
      componentList.append(empty);
    }
    componentSection.append(componentHeading, componentList);
    content.append(componentSection);
  }

  async function refreshHvacDiagrams() {
    if (!state.hvacDiagramsAvailable || !state.sessionId) return;
    cancel();
    const request = new AbortController();
    pending = request;
    const { signal } = request;
    const path = `/api/models/${state.sessionId}/hvac/diagrams`;
    byId("hvac-diagram-card").hidden = false;
    byId("hvac-diagram-status").textContent = t("hvac.diagrams_loading");
    try {
      let result;
      try {
        result = await api(path, { signal });
      } catch (error) {
        // Fetch reports a dropped connection as a TypeError, not an HTTP error.
        if (signal.aborted || !(error instanceof TypeError)) throw error;
        result = await api(path, { signal });
      }
      if (!signal.aborted) renderHvacDiagrams(result);
    } catch (error) {
      if (signal.aborted) return;
      byId("hvac-diagram-content").replaceChildren();
      byId("hvac-diagram-status").textContent = tf("hvac.diagrams_error", {
        error: error.message,
      });
      toast(error.message);
    } finally {
      if (pending === request) pending = undefined;
    }
  }
  return { refresh: refreshHvacDiagrams, cancel };
}
