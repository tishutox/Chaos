"use strict";

function defaultBackendUrl() {
  const meta = document.querySelector('meta[name="backend-url"]');
  const configured = meta && meta.getAttribute("content");
  if (configured) return configured;
  const host = window.location.hostname;
  const isLocal = host === "localhost" || host === "127.0.0.1" || /^(\d{1,3}\.){3}\d{1,3}$/.test(host);
  return isLocal ? `http://${host}:8000` : "http://localhost:8000";
}

const characterForm = document.querySelector("#character-form");
const characterFormStatus = document.querySelector("#character-form-status");
const characterPromptInput = document.querySelector("#character-prompt");
const characterPromptLabel = document.querySelector("#character-prompt-label");
const characterStep = document.querySelector("#character-step");
const characterFieldNote = document.querySelector("#character-field-note");
const characterSubmitButton = document.querySelector("#character-submit");
const characterSubmitLabel = document.querySelector("#character-submit-label");
const charactersComplete = document.querySelector("#characters-complete");
const backgroundResult = document.querySelector("#background-result");
const backgroundPreview = document.querySelector("#background-preview");
const backgroundEditButton = document.querySelector("#background-edit");
const backgroundDebug = document.querySelector("#background-debug");
const backgroundGeneratedPrompt = document.querySelector("#background-generated-prompt");
const generateAnimationButton = document.querySelector("#generate-animation");
const animationStatus = document.querySelector("#animation-status");
const animationOutput = document.querySelector("#animation-output");
const animationCanvas = document.querySelector("#story-animation");
document.querySelector("#restart-workflow").addEventListener("click", () => {
  // Reload clears only the in-memory workflow, not saved PNGs or settings.
  window.location.reload();
});
const characterList = document.querySelector("#character-list");
const charactersPlaceholder = document.querySelector("#characters-placeholder");
const characters = [];
const characterRoles = ["Abenteurer 1", "Abenteurer 2", "Abenteurer 3", "Abenteurer 4"];
const characterViews = [["right", "Seitenansicht nach rechts"]];
const walkFrames = Array.from({ length: 4 }, (_, index) => [`walk_${index + 1}`, `Schritt ${index + 1}`]);
const characterSpriteViews = [...characterViews, ...walkFrames];
const dialogueKeywords = document.querySelector("#dialogue-keywords");
const dialogueText = document.querySelector("#dialogue-text");
const dialogueSpeaker = document.querySelector("#dialogue-speaker");
const dialogueNext = document.querySelector("#dialogue-next");
let dialogueIndex = 0;
let dialogueFinished = false;
let animationFrameId = null;
let animationGenerating = false;
let animationSprites = null;
let backgroundAsset = null;
let backgroundPrompt = "";
let backgroundPreviewUrl = null;
let backgroundGenerating = false;
let backgroundEditing = false;

const textareaWrap = document.querySelector(".textarea-wrap");
const resizeHandle = textareaWrap?.querySelector(".resize-handle");
const promptTextarea = textareaWrap?.querySelector("textarea");

if (textareaWrap && resizeHandle && promptTextarea) {
  let drag = null;

  function endDrag() {
    drag = null;
    document.body.style.cursor = "";
  }

  resizeHandle.addEventListener("pointerdown", (event) => {
    event.preventDefault();
    drag = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      width: textareaWrap.offsetWidth,
      height: promptTextarea.offsetHeight,
      maxWidth: textareaWrap.parentElement ? textareaWrap.parentElement.offsetWidth : Infinity,
    };
    resizeHandle.setPointerCapture(event.pointerId);
    document.body.style.cursor = "nwse-resize";
  });

  resizeHandle.addEventListener("pointermove", (event) => {
    if (!drag || event.pointerId !== drag.pointerId) return;
    const width = Math.min(drag.maxWidth, Math.max(180, drag.width + (event.clientX - drag.startX)));
    const height = Math.max(96, drag.height + (event.clientY - drag.startY));
    textareaWrap.style.width = `${width}px`;
    promptTextarea.style.height = `${height}px`;
  });

  resizeHandle.addEventListener("pointerup", endDrag);
  resizeHandle.addEventListener("pointercancel", endDrag);
}

function saveAssets(assets) {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open("asset-generator", 1);
    request.onupgradeneeded = () => request.result.createObjectStore("assets", { keyPath: "id" });
    request.onerror = () => reject(request.error);
    request.onblocked = () => reject(new Error("Die Datenbank ist durch einen anderen Tab blockiert."));
    request.onsuccess = () => {
      const db = request.result;
      try {
        const transaction = db.transaction("assets", "readwrite");
        const ids = assets.map(() => crypto.randomUUID());
        const records = assets.map((asset, index) => ({
          id: ids[index],
          kind: asset.kind ?? "2d",
          name: asset.name,
          characterId: asset.characterId,
          view: asset.view,
          prompt: asset.prompt,
          generatedPrompt: asset.generatedPrompt,
          createdAt: new Date().toISOString(),
          linkedAssetId: ids.length > 1 ? ids[(index + 1) % ids.length] : null,
          data: asset.blob,
        }));
        const store = transaction.objectStore("assets");
        records.forEach((record) => store.add(record));
        transaction.oncomplete = () => { db.close(); resolve(ids); };
        transaction.onabort = transaction.onerror = () => {
          db.close();
          reject(transaction.error || new Error("Asset konnte nicht gespeichert werden."));
        };
      } catch (error) {
        db.close();
        reject(error);
      }
    };
  });
}

function pngBlobFromBase64(encoded) {
  if (typeof encoded !== "string" || !encoded) {
    throw new Error("ComfyUI hat eine unvollständige Sprite-Ansicht zurückgegeben.");
  }
  const binary = atob(encoded);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return new Blob([bytes], { type: "image/png" });
}

function safeFileName(name, view) {
  const safeName = name.replace(/[<>:"/\\|?*\x00-\x1f]/g, "_") || "charakter";
  return `${safeName}-${view}.png`;
}

function setCharacterStatus(element, message, error = false) {
  element.textContent = message;
  element.classList.toggle("is-error", error);
}

function getGenerationSettings() {
  const settings = JSON.parse(localStorage.getItem("asset-generator.settings.v1") || "{}");
  if (!settings || typeof settings !== "object" || Array.isArray(settings) ||
      (settings.backendUrl !== undefined && typeof settings.backendUrl !== "string") ||
      (settings.basePrompt !== undefined && typeof settings.basePrompt !== "string") ||
      (settings.negativePrompt !== undefined && typeof settings.negativePrompt !== "string")) {
    throw new Error("Die gespeicherten Einstellungen sind ungültig.");
  }
  const base = new URL(settings.backendUrl || defaultBackendUrl());
  if (!["http:", "https:"].includes(base.protocol) || base.username || base.password || base.search || base.hash) {
    throw new Error("Die Backend-URL ist ungültig.");
  }
  return { settings, backendUrl: base.href.replace(/\/+$/, "") };
}

function getNextCharacterRole() {
  return characterRoles.find((role) => !characters.some((character) => character.name === role));
}

function updateAnimationAvailability() {
  const allRolesEntered = characterRoles.every((role) => characters.some((character) => character.name === role));
  const allSpritesReady = allRolesEntered && backgroundAsset instanceof Blob && characterRoles.every((role) => {
    const character = characters.find((item) => item.name === role);
    return characterSpriteViews.every(([view]) => character.assets?.[view] instanceof Blob);
  });
  generateAnimationButton.disabled = !allSpritesReady || animationGenerating || backgroundGenerating;
  if (!allSpritesReady) {
    animationOutput.hidden = true;
    if (animationFrameId !== null) {
      cancelAnimationFrame(animationFrameId);
      animationFrameId = null;
    }
    animationSprites = null;
    animationStatus.textContent = allRolesEntered
      ? "Die Animation wird freigeschaltet, sobald Hintergrund, Seitenansichten und Laufbilder bereit sind."
      : "";
    return;
  }
  if (animationOutput.hidden && !animationStatus.textContent.startsWith("Animation fehlgeschlagen:")) {
    animationStatus.textContent = "Hintergrund und alle Sprite-Animationen sind bereit.";
  }
}

function updateCharacterFlow() {
  const nextRole = getNextCharacterRole();
  charactersPlaceholder.hidden = characters.length > 0;
  characterForm.hidden = !nextRole && Boolean(backgroundAsset) && !backgroundEditing;
  charactersComplete.hidden = !backgroundAsset;
  document.querySelector("#scene-placeholder").hidden = Boolean(backgroundAsset);
  document.querySelector("#party-complete").hidden = !characterForm.hidden;
  document.querySelectorAll(".party li").forEach((item, i) => {
    const current = characterRoles[i] === nextRole;
    const entered = characters.some(c => c.name === characterRoles[i]);
    item.classList.toggle("entered", entered);
    item.setAttribute("aria-current", current ? "step" : "false");
    item.setAttribute("aria-label", characterRoles[i] + (entered ? " angelegt" : current ? " an der Reihe" : ""));
  });
  if (nextRole) {
    characterStep.textContent = nextRole;
    characterPromptLabel.textContent = "Wie sieht die Figur aus?";
    characterPromptInput.placeholder = "Eine Waldläuferin mit kupferrotem Haar, grünem Mantel und einem Bogen …";
    characterFieldNote.textContent = "Pro Figur entstehen eine Seitenansicht und vier Laufbilder.";
    characterSubmitLabel.textContent = "Figur schmieden";
    characterPromptInput.disabled = false;
    characterSubmitButton.disabled = false;
  } else if (!backgroundAsset || backgroundEditing) {
    characterStep.textContent = backgroundEditing ? "Hintergrund ändern" : "Letzte Eingabe: Hintergrund";
    characterPromptLabel.textContent = "Beschreibung des Hintergrunds";
    characterPromptInput.placeholder = "Zum Beispiel: pixel-art Waldlichtung mit einer alten Burg im Hintergrund";
    characterFieldNote.textContent = "Der Hintergrund erhält einen durchgehenden, freien Weg von links nach rechts für deine Abenteurer.";
    characterSubmitLabel.textContent = backgroundGenerating
      ? "Hintergrund wird generiert ..."
      : backgroundEditing ? "Hintergrund neu generieren" : "Hintergrund generieren";
    characterPromptInput.disabled = backgroundGenerating;
    characterSubmitButton.disabled = backgroundGenerating;
  }
  backgroundResult.hidden = !backgroundAsset;
  updateAnimationAvailability();
}

function loadImageFromBlob(blob) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    const url = URL.createObjectURL(blob);
    image.onload = async () => {
      try {
        await image.decode();
        resolve(image);
      } catch (error) {
        reject(new Error("Ein Animationsbild konnte nicht dekodiert werden."));
      } finally {
        URL.revokeObjectURL(url);
      }
    };
    image.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error("Ein Bild für die Animation konnte nicht geladen werden."));
    };
    image.src = url;
  });
}

async function loadCroppedSprite(blob) {
  const image = await loadImageFromBlob(blob);
  const source = document.createElement("canvas");
  source.width = image.naturalWidth;
  source.height = image.naturalHeight;
  const sourceContext = source.getContext("2d", { willReadFrequently: true });
  if (!sourceContext) throw new Error("Canvas-Kontext konnte nicht erstellt werden.");
  sourceContext.drawImage(image, 0, 0);
  const pixels = sourceContext.getImageData(0, 0, source.width, source.height).data;
  let left = source.width;
  let top = source.height;
  let right = -1;
  let bottom = -1;
  for (let y = 0; y < source.height; y += 1) {
    for (let x = 0; x < source.width; x += 1) {
      if (pixels[((y * source.width) + x) * 4 + 3] > 8) {
        left = Math.min(left, x);
        top = Math.min(top, y);
        right = Math.max(right, x);
        bottom = Math.max(bottom, y);
      }
    }
  }
  if (right < left || bottom < top) throw new Error("Sprite ist vollständig transparent.");
  const sprite = document.createElement("canvas");
  sprite.width = right - left + 1;
  sprite.height = bottom - top + 1;
  const spriteContext = sprite.getContext("2d");
  if (!spriteContext) throw new Error("Sprite-Canvas konnte nicht erstellt werden.");
  spriteContext.imageSmoothingEnabled = false;
  spriteContext.drawImage(source, left, top, sprite.width, sprite.height, 0, 0, sprite.width, sprite.height);
  return sprite;
}

async function prepareAnimationSprites() {
  const entries = await Promise.all(characterRoles.map(async (role) => {
    const character = characters.find((item) => item.name === role);
    if (!character || !characterSpriteViews.every(([view]) => character.assets?.[view] instanceof Blob)) {
      throw new Error(`Seitenansicht oder Laufbilder für ${role} fehlen.`);
    }
    const views = await Promise.all(characterSpriteViews.map(async ([view]) => [
      view,
      await loadImageFromBlob(character.assets[view]),
    ]));
    return [role, Object.fromEntries(views)];
  }));
  return Object.fromEntries(entries);
}

function loopingAnimationFrame(sprites, sequence, time) {
  return sprites[`${sequence}_${(Math.floor(time * 8) % 4) + 1}`];
}

function drawAnimationBackdrop(context, image) {
  const scale = Math.max(animationCanvas.width / image.naturalWidth, animationCanvas.height / image.naturalHeight);
  const width = image.naturalWidth * scale;
  const height = image.naturalHeight * scale;
  context.imageSmoothingEnabled = false;
  context.drawImage(image, (animationCanvas.width - width) / 2, animationCanvas.height - height, width, height);
  const captionShade = context.createLinearGradient(0, 0, 0, 78);
  captionShade.addColorStop(0, "rgba(255,255,255,.88)");
  captionShade.addColorStop(1, "rgba(255,255,255,0)");
  context.fillStyle = captionShade;
  context.fillRect(0, 0, animationCanvas.width, 78);
}

function drawGroundShadow(context, sprite, x, ground, height) {
  const width = height * (sprite.width / sprite.height);
  context.fillStyle = "rgba(24, 28, 32, .24)";
  context.beginPath();
  context.ellipse(x, ground - 2, Math.max(12, width * 0.24), Math.max(3, height * 0.025), 0, 0, Math.PI * 2);
  context.fill();
}

function drawAnimationSprite(context, sprite, x, ground, height, rotation = 0, flipX = false) {
  const width = height * (sprite.width / sprite.height);
  context.save();
  context.translate(x, ground - (height / 2));
  context.rotate(rotation);
  context.scale(flipX ? -1 : 1, 1);
  context.imageSmoothingEnabled = false;
  context.drawImage(sprite, -width / 2, -height / 2, width, height);
  context.restore();
}

function updateDialogue() {
  const entry = animationSprites?.dialogue[dialogueIndex];
  dialogueSpeaker.textContent = entry?.speaker || "";
  dialogueText.textContent = entry?.text || "";
  dialogueNext.textContent = dialogueFinished ? "Dialog beendet." : !entry ? "Dialog wird vorbereitet …" : dialogueIndex === animationSprites.dialogue.length - 1 ? "Leertaste zum Beenden des Dialogs" : "Leertaste für weiter";
}

function advanceDialogue() {
  if (!animationSprites?.dialogue.length || animationOutput.hidden || dialogueFinished) return;
  if (dialogueIndex < animationSprites.dialogue.length - 1) dialogueIndex += 1;
  else {
    dialogueFinished = true;
    setCharacterStatus(animationStatus, "Dialog beendet. Mit „Von vorne“ einen neuen Workflow starten.");
  }
  updateDialogue();
}

document.addEventListener("keydown", (event) => {
  if (event.repeat || !["Enter", " "].includes(event.key) || animationOutput.hidden ||
      event.target.closest("input, textarea, select, button, a, [contenteditable]")) return;
  event.preventDefault();
  advanceDialogue();
});

function drawSpeechBubble(context, entry, speakerX) {
  const width = 340;
  const padding = 18;
  const lineHeight = 24;
  context.save();
  context.font = "18px sans-serif";
  // Wrap by character as well as by word so long words stay inside the bubble.
  const lines = [];
  let line = "";
  for (const word of entry.text.split(/\s+/)) {
    const candidate = line ? `${line} ${word}` : word;
    if (context.measureText(candidate).width <= width - padding * 2) {
      line = candidate;
      continue;
    }
    if (line) lines.push(line);
    line = "";
    for (const letter of word) {
      if (context.measureText(line + letter).width > width - padding * 2) {
        lines.push(line);
        line = "";
      }
      line += letter;
    }
  }
  if (line) lines.push(line);
  const height = 58 + lines.length * lineHeight;
  const x = Math.max(12, Math.min(animationCanvas.width - width - 12, speakerX - width / 2));
  const y = Math.max(12, 240 - height);
  const tipX = Math.max(24, Math.min(animationCanvas.width - 24, speakerX));
  const tailX = Math.max(x + 24, Math.min(x + width - 24, tipX));
  context.fillStyle = "#fffdf5";
  context.strokeStyle = "#283344";
  context.lineWidth = 3;
  context.beginPath();
  context.moveTo(x + 14, y);
  context.lineTo(x + width - 14, y);
  context.quadraticCurveTo(x + width, y, x + width, y + 14);
  context.lineTo(x + width, y + height - 14);
  context.quadraticCurveTo(x + width, y + height, x + width - 14, y + height);
  context.lineTo(tailX + 12, y + height);
  context.lineTo(tipX, y + height + 24);
  context.lineTo(tailX - 12, y + height);
  context.lineTo(x + 14, y + height);
  context.quadraticCurveTo(x, y + height, x, y + height - 14);
  context.lineTo(x, y + 14);
  context.quadraticCurveTo(x, y, x + 14, y);
  context.closePath();
  context.fill();
  context.stroke();
  context.fillStyle = "#283344";
  context.textAlign = "left";
  context.textBaseline = "top";
  context.font = "bold 17px sans-serif";
  context.fillText(entry.speaker, x + padding, y + 14, width - padding * 2);
  context.font = "18px sans-serif";
  lines.forEach((text, index) => context.fillText(text, x + padding, y + 42 + index * lineHeight));
  context.restore();
}

function drawStoryFrame(sprites, time) {
  const context = animationCanvas.getContext("2d");
  if (!context) throw new Error("Animations-Canvas ist nicht verfügbar.");
  context.clearRect(0, 0, animationCanvas.width, animationCanvas.height);
  drawAnimationBackdrop(context, sprites.background);
  // Keep the entire group visible for most of each crossing. While the user
  // reads, the walk loops without advancing or replacing the current dialogue.
  const travel = (600 + time * 48) % (animationCanvas.width + 720);
  for (const [index, role] of characterRoles.entries()) {
    const sprite = loopingAnimationFrame(sprites.characters[role], "walk", time);
    const x = travel - 160 - index * 145;
    const ground = animationCanvas.height * (500 / 540);
    drawGroundShadow(context, sprite, x, ground, 300);
    drawAnimationSprite(context, sprite, x, ground, 300);
  }
  const entry = sprites.dialogue[dialogueIndex];
  if (entry && !dialogueFinished) {
    const speakerIndex = characterRoles.indexOf(entry.speaker);
    drawSpeechBubble(context, entry, travel - 160 - speakerIndex * 145);
  }
}

function playStoryAnimation(sprites) {
  if (animationFrameId !== null) cancelAnimationFrame(animationFrameId);
  dialogueIndex = 0;
  dialogueFinished = false;
  animationOutput.hidden = false;
  updateDialogue();
  dialogueNext.focus({ preventScroll: true });
  const startedAt = performance.now();
  // Paint immediately, including on the very first playback.
  drawStoryFrame(sprites, 0);
  const render = (now) => {
    drawStoryFrame(sprites, (now - startedAt) / 1000);
    animationFrameId = requestAnimationFrame(render);
  };
  animationFrameId = requestAnimationFrame(render);
}

async function generateStoryAnimation() {
  if (!dialogueKeywords.value.trim()) {
    setCharacterStatus(animationStatus, "Bitte zuerst Stichwörter für den Dialog eingeben.", true);
    dialogueKeywords.focus();
    return;
  }
  if (animationFrameId !== null) cancelAnimationFrame(animationFrameId);
  animationFrameId = null;
  animationOutput.hidden = true;
  animationSprites = null;
  dialogueKeywords.disabled = true;
  animationGenerating = true;
  generateAnimationButton.disabled = true;
  setCharacterStatus(animationStatus, "Ollama schreibt den Dialog. Die Laufanimation wird vorbereitet.");
  try {
    const { backendUrl } = getGenerationSettings();
    const dialogueRequest = fetch(`${backendUrl}/generate-dialogue`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "omit",
      body: JSON.stringify({ keywords: dialogueKeywords.value.trim(),
        characters: characters.map(({ name, prompt }) => ({ name, description: prompt })) }),
    }).then(async (response) => {
      const dialogue = await response.json();
      if (!response.ok) throw new Error(typeof dialogue.detail === "string" ? dialogue.detail : "Dialog konnte nicht erstellt werden.");
      if (!Array.isArray(dialogue.lines) || !dialogue.lines.length) throw new Error("Ollama hat keinen Dialog geliefert.");
      return dialogue.lines;
    }).then((lines) => ({ lines }), (error) => ({ error }));
    const [charactersSprites, background] = await Promise.all([
      prepareAnimationSprites(),
      loadImageFromBlob(backgroundAsset),
    ]);
    animationSprites = { characters: charactersSprites, background, dialogue: [] };
    animationOutput.hidden = false;
    playStoryAnimation(animationSprites);
    setCharacterStatus(animationStatus, "Die Figuren laufen bereits. Ollama erstellt noch den Dialog …");
    const dialogueResult = await dialogueRequest;
    if (dialogueResult.error) throw dialogueResult.error;
    // Add the dialogue to the running scene without restarting its clock.
    animationSprites.dialogue = dialogueResult.lines;
    updateDialogue();
    dialogueNext.focus({ preventScroll: true });
    setCharacterStatus(animationStatus, "Die Figuren laufen. Dialog mit der Leertaste fortsetzen.");
  } catch (error) {
    setCharacterStatus(animationStatus, `Animation fehlgeschlagen: ${error.message}`, true);
  } finally {
    animationGenerating = false;
    dialogueKeywords.disabled = false;
    updateAnimationAvailability();
  }
}

generateAnimationButton.addEventListener("click", () => { void generateStoryAnimation(); });

function createCharacterCard(character) {
  const card = document.createElement("article");
  card.className = "character-card";
  card.dataset.characterId = character.id;

  const heading = document.createElement("div");
  heading.className = "character-card-heading";
  const title = document.createElement("h3");
  title.textContent = character.name;
  const removeButton = document.createElement("button");
  removeButton.className = "character-remove";
  removeButton.type = "button";
  removeButton.textContent = "Aus Liste entfernen";
  removeButton.addEventListener("click", () => {
    for (const [view] of characterSpriteViews) {
      const previewUrl = card.dataset[`${view}PreviewUrl`];
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    }
    const index = characters.findIndex((item) => item.id === character.id);
    if (index !== -1) characters.splice(index, 1);
    card.remove();
    updateCharacterFlow();
    const nextRole = getNextCharacterRole();
    if (nextRole) setCharacterStatus(characterFormStatus, `${nextRole} ist wieder an der Reihe.`);
  });
  heading.append(title, removeButton);

  const promptLabel = document.createElement("label");
  promptLabel.textContent = "Beschreibung / Prompt";
  const promptInput = document.createElement("textarea");
  promptInput.className = "character-description";
  promptInput.maxLength = 2000;
  promptInput.rows = 4;
  promptInput.value = character.prompt;
  promptLabel.htmlFor = `character-prompt-${character.id}`;
  promptInput.id = promptLabel.htmlFor;

  const generateButton = document.createElement("button");
  generateButton.className = "generate-button";
  generateButton.type = "button";
  generateButton.innerHTML = "Alle 5 Sprites erneut generieren <span aria-hidden=\"true\">→</span>";
  const status = document.createElement("p");
  status.className = "character-status";
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  promptInput.addEventListener("input", () => {
    character.prompt = promptInput.value;
    if (character.assets) {
      character.assets = null;
      updateAnimationAvailability();
      setCharacterStatus(status, "Beschreibung geändert. Bitte Seitenansicht und Laufbilder erneut generieren.");
    }
  });

  const promptDebug = document.createElement("details");
  promptDebug.className = "character-debug";
  promptDebug.hidden = true;
  const debugSummary = document.createElement("summary");
  debugSummary.textContent = "Ollama-Prompt anzeigen (Debug)";
  const generatedPrompt = document.createElement("pre");
  promptDebug.append(debugSummary, generatedPrompt);

  const result = document.createElement("div");
  result.className = "character-result";
  result.hidden = true;
  const viewResults = {};
  for (const [view, label] of characterViews) {
    const viewPanel = document.createElement("div");
    viewPanel.className = "character-view";
    const viewTitle = document.createElement("strong");
    viewTitle.textContent = label;
    const image = document.createElement("img");
    image.alt = `${character.name} – ${label}`;
    const download = document.createElement("a");
    download.className = "character-download";
    download.download = safeFileName(character.name, view);
    download.textContent = "PNG herunterladen";
    viewPanel.append(viewTitle, image, download);
    result.append(viewPanel);
    viewResults[view] = { image, download };
  }

  const sequenceResults = document.createElement("div");
  sequenceResults.className = "character-sequences";
  sequenceResults.hidden = true;
  for (const [titleText, frames] of [
    ["Schrittanimation", walkFrames],
  ]) {
    const details = document.createElement("details");
    details.className = "character-debug character-sequence";
    const summary = document.createElement("summary");
    summary.textContent = `${titleText} · ${frames.length} Frames`;
    const frameGrid = document.createElement("div");
    frameGrid.className = "character-sequence-grid";
    for (const [view, label] of frames) {
      const framePanel = document.createElement("div");
      framePanel.className = "character-view";
      const frameTitle = document.createElement("strong");
      frameTitle.textContent = label;
      const image = document.createElement("img");
      image.alt = `${character.name} – ${titleText} ${label}`;
      const download = document.createElement("a");
      download.className = "character-download";
      download.download = safeFileName(character.name, view);
      download.textContent = "PNG herunterladen";
      framePanel.append(frameTitle, image, download);
      frameGrid.append(framePanel);
      viewResults[view] = { image, download };
    }
    details.append(summary, frameGrid);
    sequenceResults.append(details);
  }

  const generate = () => generateCharacter(
    character, card, promptInput, generateButton, removeButton, status, promptDebug,
    generatedPrompt, result, sequenceResults, viewResults
  );
  generateButton.addEventListener("click", () => { void generate(); });
  card.append(heading, promptLabel, promptInput, generateButton, status, promptDebug, result, sequenceResults);
  return { card, generate };
}

async function generateCharacter(
  character, card, promptInput, button, removeButton, status, promptDebug,
  generatedPrompt, result, sequenceResults, viewResults
) {
  const prompt = promptInput.value.trim();
  if (!prompt) {
    setCharacterStatus(status, "Bitte eine Beschreibung eingeben.", true);
    return;
  }
  character.prompt = prompt;
  character.assets = null;
  promptInput.disabled = true;
  button.disabled = true;
  removeButton.disabled = true;
  updateAnimationAvailability();
  setCharacterStatus(status, "Die Seitenansicht wird erstellt. Danach entstehen vier Laufbilder mit derselben Referenz und festen Posen. Das dauert einige Minuten …");
  promptDebug.hidden = true;
  promptDebug.open = false;
  generatedPrompt.textContent = "";
  try {
    const { settings, backendUrl } = getGenerationSettings();
    const response = await fetch(`${backendUrl}/generate-turnaround`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "omit",
      body: JSON.stringify({
        prompt,
        role: character.name,
        base_prompt: settings.basePrompt ?? "isolated, centered",
        negative_prompt: settings.negativePrompt ?? "",
      }),
    });
    const encodedPrompt = response.headers.get("X-Generated-Prompt");
    if (encodedPrompt) {
      generatedPrompt.textContent = decodeURIComponent(encodedPrompt);
      promptDebug.hidden = false;
    }
    if (!response.ok) {
      let detail = `HTTP ${response.status}`;
      if (response.headers.get("content-type")?.includes("application/json")) {
        const error = await response.json();
        if (typeof error.detail === "string") detail = error.detail;
      }
      throw new Error(detail);
    }
    const turnaround = await response.json();
    if (!Array.isArray(turnaround.walk_frames) || turnaround.walk_frames.length !== walkFrames.length) {
      throw new Error("ComfyUI hat nicht alle vier Laufbilder zurückgegeben.");
    }
    const assets = Object.fromEntries(characterViews.map(([view]) => [
      view,
      pngBlobFromBase64(turnaround[view]),
    ]));

    for (const [index, [view]] of walkFrames.entries()) {
      assets[view] = pngBlobFromBase64(turnaround.walk_frames[index]);
    }

    character.assets = assets;
    if (typeof turnaround.ollama_prompt === "string" && !generatedPrompt.textContent) {
      generatedPrompt.textContent = turnaround.ollama_prompt;
      promptDebug.hidden = false;
    }
    for (const [view] of characterSpriteViews) {
      const previousUrl = card.dataset[`${view}PreviewUrl`];
      if (previousUrl) URL.revokeObjectURL(previousUrl);
      const previewUrl = URL.createObjectURL(assets[view]);
      card.dataset[`${view}PreviewUrl`] = previewUrl;
      viewResults[view].image.src = previewUrl;
      viewResults[view].download.href = previewUrl;
    }
    result.hidden = false;
    sequenceResults.hidden = false;
    try {
      const ids = await saveAssets(characterSpriteViews.map(([view, label]) => ({
        blob: assets[view],
        name: `${character.name} - ${label}`,
        characterId: character.id,
        view,
        prompt,
        generatedPrompt: generatedPrompt.textContent,
      })));
      characterSpriteViews.forEach(([view], index) => {
        card.dataset[`${view}AssetId`] = ids[index];
      });
    } catch (error) {
      throw new Error(`Sprites erstellt, aber nicht lokal gespeichert: ${error.message}. Die Downloads sind weiterhin verfügbar.`);
    }
    setCharacterStatus(status, "Seitenansicht und vier Laufbilder erstellt und lokal gespeichert.");
  } catch (error) {
    setCharacterStatus(status, `Fehler: ${error.message}`, true);
  } finally {
    promptInput.disabled = false;
    button.disabled = false;
    removeButton.disabled = false;
    updateAnimationAvailability();
  }
}

async function generateBackground(prompt) {
  if (!prompt) {
    setCharacterStatus(characterFormStatus, "Bitte eine Beschreibung für den Hintergrund eingeben.", true);
    return;
  }
  backgroundGenerating = true;
  updateCharacterFlow();
  backgroundDebug.hidden = true;
  backgroundDebug.open = false;
  backgroundGeneratedPrompt.textContent = "";
  setCharacterStatus(characterFormStatus, "Der Hintergrund wird erstellt. Das kann einige Minuten dauern …");
  try {
    const { settings, backendUrl } = getGenerationSettings();
    const response = await fetch(`${backendUrl}/generate-background`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "omit",
      body: JSON.stringify({ prompt, negative_prompt: settings.negativePrompt ?? "" }),
    });
    const encodedPrompt = response.headers.get("X-Generated-Prompt");
    if (encodedPrompt) {
      backgroundGeneratedPrompt.textContent = decodeURIComponent(encodedPrompt);
      backgroundDebug.hidden = false;
    }
    if (!response.ok) {
      let detail = `HTTP ${response.status}`;
      if (response.headers.get("content-type")?.includes("application/json")) {
        const error = await response.json();
        if (typeof error.detail === "string") detail = error.detail;
      }
      throw new Error(detail);
    }
    const blob = await response.blob();
    if (blob.type !== "image/png" || blob.size === 0) {
      throw new Error("Der Dienst hat kein gültiges PNG zurückgegeben.");
    }
    try {
      await saveAssets([{
        blob,
        kind: "background",
        name: "Animationshintergrund",
        prompt,
        generatedPrompt: backgroundGeneratedPrompt.textContent,
      }]);
    } catch (error) {
      throw new Error(`Hintergrund erstellt, aber nicht lokal gespeichert: ${error.message}`);
    }
    if (backgroundPreviewUrl) URL.revokeObjectURL(backgroundPreviewUrl);
    backgroundAsset = blob;
    backgroundPrompt = prompt;
    backgroundPreviewUrl = URL.createObjectURL(blob);
    backgroundPreview.src = backgroundPreviewUrl;
    backgroundEditing = false;
    setCharacterStatus(characterFormStatus, "Hintergrund erstellt und lokal gespeichert.");
    updateCharacterFlow();
  } catch (error) {
    setCharacterStatus(characterFormStatus, `Fehler: ${error.message}`, true);
  } finally {
    backgroundGenerating = false;
    updateCharacterFlow();
  }
}

updateCharacterFlow();

characterForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const prompt = characterPromptInput.value.trim();
  const role = getNextCharacterRole();
  if (!prompt) {
    setCharacterStatus(
      characterFormStatus,
      role ? "Bitte eine Beschreibung für diesen Abenteurer eingeben." : "Bitte eine Beschreibung für den Hintergrund eingeben.",
      true
    );
    return;
  }
  if (!role) {
    void generateBackground(prompt);
    return;
  }
  const character = { id: crypto.randomUUID(), name: role, prompt };
  characters.push(character);
  const characterCard = createCharacterCard(character);
  characterList.append(characterCard.card);
  characterForm.reset();
  updateCharacterFlow();
  void characterCard.generate();

  const nextRole = getNextCharacterRole();
  if (nextRole) {
    characterPromptInput.focus();
    setCharacterStatus(characterFormStatus, `${role} wurde hinzugefügt und wird generiert. Als Nächstes: ${nextRole}.`);
  }
});

backgroundEditButton.addEventListener("click", () => {
  backgroundEditing = true;
  characterPromptInput.value = backgroundPrompt;
  updateCharacterFlow();
  characterPromptInput.focus();
});
