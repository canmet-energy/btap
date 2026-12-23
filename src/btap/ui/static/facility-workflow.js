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
