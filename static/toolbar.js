"use strict";

const exportButton = document.querySelector(".export-button");
const exportMenu = document.querySelector(".export-menu");
const settingsToggle = document.querySelector("#settings-toggle");
const settingsPopover = document.querySelector("#settings-popover");

function setExportOpen(open) {
  exportButton.setAttribute("aria-expanded", String(open));
  exportMenu.hidden = !open;
}
function setSettingsOpen(open) {
  settingsToggle.setAttribute("aria-expanded", String(open));
  settingsPopover.hidden = !open;
  if (open) setExportOpen(false);
}
settingsToggle.addEventListener("click", () => setSettingsOpen(settingsPopover.hidden));
document.querySelector("#settings-close").addEventListener("click", () => {
  setSettingsOpen(false);
  settingsToggle.focus();
});
exportButton.addEventListener("click", () => {
  const open = exportMenu.hidden;
  setSettingsOpen(false);
  setExportOpen(open);
});
document.addEventListener("click", (event) => {
  if (!event.target.closest("#settings-popover, #settings-toggle")) setSettingsOpen(false);
  if (!event.target.closest(".export")) setExportOpen(false);
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (!settingsPopover.hidden) {
    setSettingsOpen(false);
    settingsToggle.focus();
  } else if (!exportMenu.hidden) {
    setExportOpen(false);
    exportButton.focus();
  }
});
