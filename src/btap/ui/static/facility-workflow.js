"use strict";

const FACILITY_FIELDS = {
  Building: new Set([
    "Name",
    "North Axis",
    "Nominal Floor to Floor Height",
    "Space Type Name",
    "Default Construction Set Name",
    "Default Schedule Set Name",
    "Standards Number of Stories",
    "Standards Number of Above Ground Stories",
    "Standards Template",
    "Standards Building Type",
    "Standards Number of Living Units",
    "Relocatable",
    "Nominal Floor to Ceiling Height",
  ]),
  BuildingStory: new Set([
    "Name",
    "Nominal Z Coordinate",
    "Nominal Floor to Floor Height",
    "Default Construction Set Name",
    "Default Schedule Set Name",
    "Nominal Floor to Ceiling Height",
  ]),
};

export function facilityPropertyFieldIds(type, schema) {
  const supported = FACILITY_FIELDS[type];
  if (!supported) return null;
  return schema.fields
    .filter((field) => field.editable && supported.has(field.name))
    .map((field) => field.id);
}

export function createFacilityWorkflow({
  state, byId, api, t, tf, typeLabel, openBrowserObject,
}) {
  let request = 0;

  function editButton(type, object) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary facility-edit";
    button.textContent = t(
      type === "Building" ? "facility.edit_building" : "facility.edit_story",
    );
    button.setAttribute(
      "aria-label",
      tf(
        type === "Building" ? "facility.edit_building_named" : "facility.edit_story_named",
        { name: object.name },
      ),
    );
    button.addEventListener("click", () => {
      void openBrowserObject(type, object.handle, object.name, true);
    });
    return button;
  }

  function spaceList(spaces) {
    const list = document.createElement("ul");
    list.className = "facility-spaces";
    for (const space of spaces) {
      const item = document.createElement("li");
      item.className = "facility-space";
      item.dataset.handle = space.handle;
      item.textContent = space.name;
      list.append(item);
    }
    return list;
  }

  function render(facility) {
    const root = byId("facility-tools");
    root.replaceChildren();

    const buildingCard = document.createElement("section");
    buildingCard.className = "card facility-building";
    const buildingHeading = document.createElement("div");
    buildingHeading.className = "facility-heading";
    const buildingTitle = document.createElement("h2");
    buildingTitle.textContent = typeLabel("Building");
    buildingHeading.append(buildingTitle);
    if (facility.building) {
      buildingHeading.append(editButton("Building", facility.building));
    }
    buildingCard.append(buildingHeading);
    if (facility.building) {
      const name = document.createElement("p");
      name.className = "facility-object-name";
      name.textContent = facility.building.name;
      buildingCard.append(name);
    } else {
      const empty = document.createElement("p");
      empty.className = "facility-empty";
      empty.textContent = t("browser.no_objects");
      buildingCard.append(empty);
    }
    root.append(buildingCard);

    const storiesHeading = document.createElement("h2");
    storiesHeading.textContent = typeLabel("BuildingStory");
    root.append(storiesHeading);
    if (!facility.stories.length) {
      const empty = document.createElement("p");
      empty.className = "facility-empty";
      empty.textContent = t("facility.no_stories");
      root.append(empty);
    }

    for (const story of facility.stories) {
      const card = document.createElement("section");
      card.className = "card facility-story";
      card.dataset.handle = story.handle;
      const heading = document.createElement("div");
      heading.className = "facility-heading";
      const title = document.createElement("h3");
      title.textContent = story.name;
      heading.append(title, editButton("BuildingStory", story));
      card.append(heading);
      const spacesHeading = document.createElement("h4");
      spacesHeading.textContent = tf("facility.story_spaces", {
        count: String(story.spaces.length),
      });
      card.append(spacesHeading);
      if (story.spaces.length) {
        card.append(spaceList(story.spaces));
      } else {
        const empty = document.createElement("p");
        empty.className = "facility-empty";
        empty.textContent = t("facility.no_story_spaces");
        card.append(empty);
      }
      root.append(card);
    }

    if (facility.unassigned_spaces.length) {
      const card = document.createElement("section");
      card.className = "card facility-unassigned";
      const heading = document.createElement("h3");
      heading.textContent = tf("facility.unassigned_spaces", {
        count: String(facility.unassigned_spaces.length),
      });
      card.append(heading, spaceList(facility.unassigned_spaces));
      root.append(card);
    }
  }

  async function refresh() {
    const currentRequest = ++request;
    const sessionId = state.sessionId;
    if (!sessionId) {
      byId("facility-tools").replaceChildren();
      return;
    }
    try {
      const facility = await api(`/api/models/${sessionId}/facility`);
      if (currentRequest === request && sessionId === state.sessionId) render(facility);
    } catch (error) {
      if (currentRequest === request) {
        byId("facility-tools").replaceChildren();
        const message = document.createElement("p");
        message.className = "facility-empty";
        message.textContent = error.message;
        byId("facility-tools").append(message);
      }
    }
  }

  return { refresh };
}
