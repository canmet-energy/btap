export function createLoadWorkflow() {
  const LOAD_DEFINITION_MODES = {
    "Lights:Definition": {
      mode: "Design Level Calculation Method",
      fields: {
        LightingLevel: "Lighting Level",
        "Watts/Area": "Watts per Space Floor Area",
        "Watts/Person": "Watts per Person",
      },
    },
    "ElectricEquipment:Definition": {
      mode: "Design Level Calculation Method",
      fields: {
        EquipmentLevel: "Design Level",
        "Watts/Area": "Watts per Space Floor Area",
        "Watts/Person": "Watts per Person",
      },
    },
    "People:Definition": {
      mode: "Number of People Calculation Method",
      fields: {
        People: "Number of People",
        "People/Area": "People per Space Floor Area",
        "Area/Person": "Space Floor Area per Person",
      },
    },
  };

  function renderLoadDefinition(type, card, fieldNodes) {
    const definition = LOAD_DEFINITION_MODES[type];
    if (!definition) return;

    card.dataset.loadRole = "definition";
    const modeNode = fieldNodes.find(({ field }) => field.name === definition.mode);
    const valueNodes = new Map(
      Object.entries(definition.fields).map(([mode, name]) => [
        mode,
        fieldNodes.find(({ field }) => field.name === name),
      ]),
    );
    if (!modeNode || [...valueNodes.values()].some((node) => !node)) return;

    modeNode.input.classList.add("load-calculation-method");
    valueNodes.forEach((node, mode) => {
      node.input.closest(".field").dataset.loadCalculationMode = mode;
    });
    const updateVisibleMode = () => {
      const selectedMode = modeNode.input.value;
      valueNodes.forEach((node, mode) => {
        const wrapper = node.input.closest(".field");
        wrapper.hidden = mode !== selectedMode;
        wrapper.style.display = wrapper.hidden ? "none" : "";
      });
    };
    if (modeNode.input.dataset.loadModeListener !== "true") {
      modeNode.input.addEventListener("change", updateVisibleMode);
      modeNode.input.dataset.loadModeListener = "true";
    }
    updateVisibleMode();
  }
  return { renderDefinition: renderLoadDefinition };
}
