"use strict";

const STORAGE_KEY = "asset-generator.settings.v1";
const defaults = {
  basePrompt: "isolated, centered",
  negativePrompt: "blurry, cropped, text, watermark",
};
const form = document.querySelector("#settings-form");
const saveStatus = document.querySelector("#save-status");

function validateSettings(settings) {
  if (!settings || typeof settings !== "object" || Array.isArray(settings)) {
    throw new Error("Ungültige Einstellungen.");
  }
  for (const [key, value] of Object.entries(defaults)) {
    if (typeof settings[key] !== typeof value) throw new Error(`Ungültiger Wert für ${key}.`);
  }
  return Object.fromEntries(Object.keys(defaults).map((key) => [key, settings[key]]));
}

function readForm() {
  const settings = {};
  for (const [key, value] of Object.entries(defaults)) {
    const field = form.elements.namedItem(key);
    settings[key] = typeof value === "boolean" ? field.checked : field.value.trim();
  }
  return validateSettings(settings);
}

function fillForm(settings) {
  for (const [key, value] of Object.entries(settings)) {
    const field = form.elements.namedItem(key);
    if (typeof value === "boolean") field.checked = value;
    else field.value = value;
  }
}

function showStatus(element, message, error = false) {
  element.textContent = message;
  element.classList.toggle("is-error", error);
}

try {
  const stored = localStorage.getItem(STORAGE_KEY);
  fillForm(stored === null ? defaults : validateSettings({ ...defaults, ...JSON.parse(stored) }));
} catch (error) {
  fillForm(defaults);
  showStatus(saveStatus, `Gespeicherte Einstellungen konnten nicht geladen werden: ${error.message}`, true);
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(readForm()));
    showStatus(saveStatus, "Einstellungen gespeichert.");
  } catch (error) {
    showStatus(saveStatus, `Einstellungen konnten nicht gespeichert werden: ${error.message}`, true);
  }
});
