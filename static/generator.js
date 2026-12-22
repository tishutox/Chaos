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
const characterNameInput = document.querySelector("#character-name");
const characterNameField = document.querySelector("#character-name-field");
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
let preparedAnimationScene = null;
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

function writeAssets(write) {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open("asset-generator", 1);
    request.onupgradeneeded = () => request.result.createObjectStore("assets", { keyPath: "id" });
    request.onerror = () => reject(request.error);
    request.onblocked = () => reject(new Error("Die Datenbank ist durch einen anderen Tab blockiert."));
    request.onsuccess = () => {
      const db = request.result;
      try {
        const transaction = db.transaction("assets", "readwrite");
        const result = write(transaction.objectStore("assets"));
        transaction.oncomplete = () => { db.close(); resolve(result); };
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

function saveAssets(assets) {
  return writeAssets((store) => {
    const ids = assets.map(() => crypto.randomUUID());
    assets.forEach((asset, index) => store.add({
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
    return ids;
  });
}

function renameSavedSprites(card, character) {
  if (!card.dataset.rightAssetId) return;
  return writeAssets((store) => {
    for (const [view, label] of characterSpriteViews) {
      const read = store.get(card.dataset[`${view}AssetId`]);
      read.onsuccess = () => {
        const asset = read.result;
        if (asset?.characterId === character.id) {
          asset.name = `${character.name} - ${label}`;
          store.put(asset);
        }
      };
    }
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

async function readSpriteStream(response, showPreview) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw new Error("Die Sprite-Generierung wurde unterbrochen.");
      const lines = (pending + value).split("\n");
      pending = lines.pop();
      for (const line of lines) {
        const event = JSON.parse(line);
        if (event.preview) showPreview(event.preview);
        if (event.error) throw new Error(event.error);
        if (event.result) return event.result;
      }
    }
  } finally {
    await reader.cancel();
  }
}

function showReference(character, encoded) {
  setReferencePreview(character, pngBlobFromBase64(encoded));
}

function setReferencePreview(character, blob) {
  const gallery = document.querySelector("#reference-previews");
  if (!character.preview) {
    character.preview = document.createElement("img");
    gallery.append(character.preview);
  } else {
    URL.revokeObjectURL(character.preview.src);
  }
  character.preview.alt = character.name;
  character.preview.title = character.name;
  character.preview.src = URL.createObjectURL(blob);
  gallery.hidden = false;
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
      (settings.basePrompt !== undefined && typeof settings.basePrompt !== "string") ||
      (settings.negativePrompt !== undefined && typeof settings.negativePrompt !== "string")) {
    throw new Error("Die gespeicherten Einstellungen sind ungültig.");
  }
  const base = new URL(defaultBackendUrl());
  if (!["http:", "https:"].includes(base.protocol) || base.username || base.password || base.search || base.hash) {
    throw new Error("Die Backend-URL ist ungültig.");
  }
  return { settings, backendUrl: base.href.replace(/\/+$/, "") };
}

// A party slot stays fixed even if the player changes the display name.
function characterByRole(role) {
  return characters.find((character) => character.role === role);
}

function getNextCharacterRole() {
  return characterRoles.find((role) => !characterByRole(role));
}

function updateAnimationAvailability() {
  const allRolesEntered = characterRoles.every(characterByRole);
  const allSpritesReady = allRolesEntered && backgroundAsset instanceof Blob && characterRoles.every((role) => {
    const character = characterByRole(role);
    return characterSpriteViews.every(([view]) => character.assets?.[view] instanceof Blob);
  });
  const loading = backgroundGenerating || characters.some((character) => character.generating);
  const ready = allSpritesReady && !loading && !backgroundEditing;
  charactersComplete.hidden = !ready;
  document.querySelector("#scene-placeholder").hidden = ready;
  document.querySelector("#scene-spinner").hidden = !loading;
  document.querySelector("#scene-progress").textContent = loading
    ? "Die Sprites und die Kulisse werden vorbereitet …"
    : "Sobald alle Laufbilder und die Kulisse fertig sind, kannst du den Dialog eingeben.";
  dialogueKeywords.disabled = !ready || animationGenerating;
  generateAnimationButton.disabled = !ready || animationGenerating;
  if (!ready) {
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

function updatePartySteps(nextRole) {
  document.querySelectorAll(".party li").forEach((item, i) => {
    const current = characterRoles[i] === nextRole;
    const character = characterByRole(characterRoles[i]);
    item.classList.toggle("entered", Boolean(character));
    item.setAttribute("aria-current", current ? "step" : "false");
    item.title = character?.name ?? characterRoles[i];
    item.setAttribute("aria-label", item.title + (character ? " angelegt" : current ? " an der Reihe" : ""));
  });
}

function updateCharacterFlow() {
  const nextRole = getNextCharacterRole();
  charactersPlaceholder.hidden = characters.length > 0;
  characterForm.hidden = !nextRole && Boolean(backgroundAsset) && !backgroundEditing;
  document.querySelector("#party-complete").hidden = !characterForm.hidden;
  updatePartySteps(nextRole);
  characterNameField.hidden = !nextRole;
  characterNameInput.disabled = !nextRole;
  if (nextRole) {
    characterStep.textContent = nextRole;
    characterNameInput.placeholder = nextRole;
    characterPromptLabel.textContent = "Wie sieht die Figur aus?";
    characterPromptInput.placeholder = "Ein Zauberer mit blauer Robe";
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

async function mirrorSprite(blob) {
  const image = await loadImageFromBlob(blob);
  const canvas = document.createElement("canvas");
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  const context = canvas.getContext("2d");
  context.translate(canvas.width, 0);
  context.scale(-1, 1);
  context.drawImage(image, 0, 0);
  return new Promise((resolve, reject) => canvas.toBlob((png) => {
    if (png) resolve(png);
    else reject(new Error("Das gespiegelte PNG konnte nicht gespeichert werden."));
  }, "image/png"));
}

function showCharacterSprites(card, assets, viewResults) {
  for (const [view] of characterSpriteViews) {
    const previousUrl = card.dataset[`${view}PreviewUrl`];
    if (previousUrl) URL.revokeObjectURL(previousUrl);
    const url = URL.createObjectURL(assets[view]);
    card.dataset[`${view}PreviewUrl`] = url;
    viewResults[view].image.src = url;
    viewResults[view].download.href = url;
  }
}

async function loadAnimationSprite(blob) {
  const image = await loadImageFromBlob(blob);
  const source = document.createElement("canvas");
  source.width = image.naturalWidth;
  source.height = image.naturalHeight;
  const sourceContext = source.getContext("2d", { willReadFrequently: true });
  if (!sourceContext) throw new Error("Canvas-Kontext konnte nicht erstellt werden.");
  sourceContext.drawImage(image, 0, 0);
  const pixels = sourceContext.getImageData(0, 0, source.width, source.height).data;
  // Keep the shared frame scale and horizontal registration. Only the
  // transparent padding below the planted foot varies from pose to pose.
  for (let alpha = pixels.length - 1; alpha >= 0; alpha -= 4) {
    if (pixels[alpha] >= 128) {
      const bottom = Math.floor(alpha / (source.width * 4)) + 1;
      return { image, baseline: bottom / source.height };
    }
  }
  throw new Error("Sprite ist vollständig transparent.");
}

async function prepareAnimationSprites() {
  const entries = await Promise.all(characterRoles.map(async (role) => {
    const character = characterByRole(role);
    if (!character || !characterSpriteViews.every(([view]) => character.assets?.[view] instanceof Blob)) {
      throw new Error(`Seitenansicht oder Laufbilder für ${role} fehlen.`);
    }
    const views = await Promise.all(walkFrames.map(async ([view]) => [
      view,
      await loadAnimationSprite(character.assets[view]),
    ]));
    return [role, Object.fromEntries(views)];
  }));
  return Object.fromEntries(entries);
}

async function prepareAnimationScene() {
  const cast = characterRoles.map(characterByRole);
  const characterAssets = cast.map((character) => character?.assets);
  const sourceBackground = backgroundAsset;
  if (preparedAnimationScene?.backgroundAsset === sourceBackground &&
      preparedAnimationScene.characterAssets.every((assets, index) => assets === characterAssets[index])) {
    return preparedAnimationScene;
  }
  const [characters, background] = await Promise.all([
    prepareAnimationSprites(),
    loadImageFromBlob(sourceBackground),
  ]);
  if (backgroundAsset !== sourceBackground ||
      characterRoles.some((role, index) => characterByRole(role)?.assets !== characterAssets[index])) {
    throw new Error("Die Szene wurde geändert. Starte die Animation erneut.");
  }
  preparedAnimationScene = { backgroundAsset: sourceBackground, characterAssets, characters, background };
  return preparedAnimationScene;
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

function drawGroundShadow(context, x, ground, width, height) {
  context.fillStyle = "rgba(24, 28, 32, .24)";
  context.beginPath();
  context.ellipse(x, ground - 2, Math.max(12, width * 0.24), Math.max(3, height * 0.025), 0, 0, Math.PI * 2);
  context.fill();
}

function drawAnimationSprite(context, { image, baseline }, x, ground, height) {
  const width = height * (image.naturalWidth / image.naturalHeight);
  drawGroundShadow(context, x, ground, width, height);
  context.imageSmoothingEnabled = false;
  context.drawImage(image, x - width / 2, Math.round(ground - baseline * height), width, height);
}

function updateDialogue() {
  const entry = animationSprites?.dialogue[dialogueIndex];
  dialogueSpeaker.textContent = entry?.character.name || "";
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
  const padding = 16;
  const lineHeight = 24;
  const dialogueFont = '700 18px "LINE Seed JP", sans-serif';
  context.save();
  context.font = dialogueFont;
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
  const textTop = padding + 24;
  const height = textTop + lines.length * lineHeight + padding;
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
  context.font = '800 17px "LINE Seed JP", sans-serif';
  context.fillText(entry.character.name, x + padding, y + padding, width - padding * 2);
  context.font = dialogueFont;
  lines.forEach((text, index) => context.fillText(text, x + padding, y + textTop + index * lineHeight));
  context.restore();
}

function drawStoryFrame(sprites, time) {
  const context = animationCanvas.getContext("2d");
  if (!context) throw new Error("Animations-Canvas ist nicht verfügbar.");
  context.clearRect(0, 0, animationCanvas.width, animationCanvas.height);
  drawAnimationBackdrop(context, sprites.background);
  // Wrap each walker only when its whole sprite is outside the canvas.
  const spriteHeight = 300;
  const spacing = animationCanvas.width * .15;
  const firstPosition = animationCanvas.width * .10 + (characterRoles.length - 1) * spacing;
  const margin = spriteHeight / 2;
  const loopWidth = animationCanvas.width + 2 * margin;
  const walkerX = (index) => (firstPosition + margin - index * spacing + time * 48) % loopWidth - margin;
  const ground = animationCanvas.height * (500 / 540);
  for (const [index, role] of characterRoles.entries()) {
    const sprite = loopingAnimationFrame(sprites.characters[role], "walk", time);
    drawAnimationSprite(context, sprite, walkerX(index), ground, spriteHeight);
  }
  const entry = sprites.dialogue[dialogueIndex];
  if (entry && !dialogueFinished) {
    const speakerIndex = characterRoles.indexOf(entry.character.role);
    drawSpeechBubble(context, entry, walkerX(speakerIndex));
  }
}

function playStoryAnimation(sprites) {
  if (animationFrameId !== null) cancelAnimationFrame(animationFrameId);
  dialogueIndex = 0;
  dialogueFinished = false;
  animationOutput.hidden = false;
  updateDialogue();
  animationCanvas.scrollIntoView({ block: "nearest", inline: "nearest" });
  dialogueNext.focus({ preventScroll: true });
  let lastFrameAt = performance.now();
  let elapsed = 0;
  // Paint immediately, including on the very first playback.
  drawStoryFrame(sprites, 0);
  const render = (now) => {
    // A hidden or throttled tab must not skip ahead when rendering resumes.
    elapsed += Math.max(0, Math.min(now - lastFrameAt, 100)) / 1000;
    lastFrameAt = now;
    drawStoryFrame(sprites, elapsed);
    animationFrameId = requestAnimationFrame(render);
  };
  animationFrameId = requestAnimationFrame(render);
}

async function generateStoryAnimation() {
  if (generateAnimationButton.disabled) return;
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
    // Keep a snapshot of the names sent to Ollama. Even if a name changes
    // mid-request, the returned lines still belong to the same character.
    const cast = characterRoles.map(characterByRole);
    const names = cast.map((character) => character.name);
    const duplicates = new Set(names).size !== names.length;
    const speakers = cast.map(({ name, prompt }, index) => ({
      name: duplicates ? `${index + 1}. ${Array.from(name).slice(0, 77).join("")}` : name,
      description: prompt,
    }));
    const dialogueRequest = fetch(`${backendUrl}/generate-dialogue`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "omit",
      body: JSON.stringify({ keywords: dialogueKeywords.value.trim(), characters: speakers }),
    }).then(async (response) => {
      const dialogue = await response.json();
      if (!response.ok) throw new Error(typeof dialogue.detail === "string" ? dialogue.detail : "Dialog konnte nicht erstellt werden.");
      if (!Array.isArray(dialogue.lines) || !dialogue.lines.length) throw new Error("Ollama hat keinen Dialog geliefert.");
      return dialogue.lines.map(({ speaker, text }) => {
        const character = cast[speakers.findIndex(({ name }) => name === speaker)];
        if (!character) throw new Error("Unbekannter Sprecher im Dialog.");
        return { character, text };
      });
    }).then((lines) => ({ lines }), (error) => ({ error }));
    const scene = await prepareAnimationScene();
    animationSprites = { characters: scene.characters, background: scene.background, dialogue: [] };
    animationOutput.hidden = false;
    playStoryAnimation(animationSprites);
    setCharacterStatus(animationStatus, "Die Figuren laufen bereits. Ollama erstellt noch den Dialog …");
    const dialogueResult = await dialogueRequest;
    if (dialogueResult.error) throw dialogueResult.error;
    if (!animationSprites) return;
    // Add the dialogue to the running scene without restarting its clock.
    animationSprites.dialogue = dialogueResult.lines;
    updateDialogue();
    dialogueNext.focus({ preventScroll: true });
    setCharacterStatus(animationStatus, "Die Figuren laufen. Dialog mit der Leertaste fortsetzen.");
  } catch (error) {
    setCharacterStatus(animationStatus, `Animation fehlgeschlagen: ${error.message}`, true);
  } finally {
    animationGenerating = false;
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
  const nameInput = document.createElement("input");
  nameInput.type = "text";
  nameInput.className = "character-card-name";
  nameInput.maxLength = characterNameInput.maxLength;
  nameInput.placeholder = character.role;
  nameInput.autocomplete = "off";
  nameInput.title = "Namen ändern";
  nameInput.setAttribute("aria-label", `Name von ${character.role} ändern`);
  const removeButton = document.createElement("button");
  removeButton.className = "character-remove";
  removeButton.type = "button";
  removeButton.textContent = "Aus Liste entfernen";
  removeButton.addEventListener("click", () => {
    if (character.preview) {
      URL.revokeObjectURL(character.preview.src);
      character.preview.remove();
      const gallery = document.querySelector("#reference-previews");
      gallery.hidden = !gallery.childElementCount;
    }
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
  heading.append(nameInput, removeButton);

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
  const mirrorButton = document.createElement("button");
  mirrorButton.type = "button";
  mirrorButton.className = "character-remove";
  mirrorButton.textContent = "Blickrichtung spiegeln";
  mirrorButton.title = "Seitenansicht und alle Laufbilder horizontal spiegeln";
  const viewResults = {};
  for (const [view, label] of characterViews) {
    const viewPanel = document.createElement("div");
    viewPanel.className = "character-view";
    const viewTitle = document.createElement("strong");
    viewTitle.textContent = label;
    const image = document.createElement("img");
    const download = document.createElement("a");
    download.className = "character-download";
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
      const download = document.createElement("a");
      download.className = "character-download";
      download.textContent = "PNG herunterladen";
      framePanel.append(frameTitle, image, download);
      frameGrid.append(framePanel);
      viewResults[view] = { image, download };
    }
    details.append(summary, frameGrid);
    sequenceResults.append(details);
  }

  function displayName() {
    if (character.preview) character.preview.alt = character.preview.title = character.name;
    nameInput.value = character.name;
    card.setAttribute("aria-label", character.name);
    for (const [view, label] of characterSpriteViews) {
      viewResults[view].image.alt = `${character.name} – ${label}`;
      viewResults[view].download.download = safeFileName(character.name, view);
    }
  }
  displayName();
  mirrorButton.addEventListener("click", async () => {
    if (!character.assets || character.generating || animationGenerating) return;
    mirrorButton.disabled = true;
    generateButton.disabled = true;
    removeButton.disabled = true;
    promptInput.disabled = true;
    try {
      const mirrored = Object.fromEntries(await Promise.all(characterSpriteViews.map(async ([view]) => [
        view, await mirrorSprite(character.assets[view]),
      ])));
      // Update stored PNGs before swapping out the visible set.
      if (card.dataset.rightAssetId) {
        await writeAssets((store) => {
          for (const [view] of characterSpriteViews) {
            const read = store.get(card.dataset[`${view}AssetId`]);
            read.onsuccess = () => {
              const asset = read.result;
              if (asset?.characterId === character.id) store.put({ ...asset, data: mirrored[view] });
            };
          }
        });
      }
      character.assets = mirrored;
      setReferencePreview(character, mirrored.right);
      showCharacterSprites(card, mirrored, viewResults);
      if (animationSprites) {
        animationSprites.characters[character.role] = Object.fromEntries(
          await Promise.all(walkFrames.map(async ([view]) => [view, await loadAnimationSprite(mirrored[view])])));
      }
      setCharacterStatus(status, "Blickrichtung der Seitenansicht und Laufbilder gespiegelt.");
    } catch (error) {
      setCharacterStatus(status, error.message, true);
    } finally {
      mirrorButton.disabled = false;
      generateButton.disabled = false;
      removeButton.disabled = false;
      promptInput.disabled = false;
    }
  });
  nameInput.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "Escape") nameInput.value = character.name;
    if (event.key === "Enter" || event.key === "Escape") nameInput.blur();
  });
  nameInput.addEventListener("change", async () => {
    const name = nameInput.value.trim() || character.role;
    nameInput.value = name;
    if (name === character.name) return;
    character.name = name;
    displayName();
    updatePartySteps(getNextCharacterRole());
    if (animationSprites) updateDialogue();
    try {
      await renameSavedSprites(card, character);
    } catch (error) {
      setCharacterStatus(status, `Name für den ZIP-Export nicht gespeichert: ${error.message}`, true);
    }
  });

  const generate = () => generateCharacter(
    character, card, promptInput, generateButton, removeButton, status, promptDebug,
    generatedPrompt, result, sequenceResults, viewResults
  );
  generateButton.addEventListener("click", () => { void generate(); });
  result.append(mirrorButton);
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
  character.generating = true;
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
    const response = await fetch(`${backendUrl}/generate-turnaround-stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "omit",
      body: JSON.stringify({
        prompt,
        role: character.role,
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
    const turnaround = await readSpriteStream(response, (preview) => showReference(character, preview));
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
    showCharacterSprites(card, assets, viewResults);
    result.hidden = false;
    sequenceResults.hidden = false;
    try {
      const savedName = character.name;
      const ids = await saveAssets(characterSpriteViews.map(([view, label]) => ({
        blob: assets[view],
        name: `${savedName} - ${label}`,
        characterId: character.id,
        view,
        prompt,
        generatedPrompt: generatedPrompt.textContent,
      })));
      characterSpriteViews.forEach(([view], index) => {
        card.dataset[`${view}AssetId`] = ids[index];
      });
      if (savedName !== character.name) await renameSavedSprites(card, character);
    } catch (error) {
      throw new Error(`Sprites erstellt, aber nicht lokal gespeichert: ${error.message}. Die Downloads sind weiterhin verfügbar.`);
    }
    setCharacterStatus(status, "Seitenansicht und vier Laufbilder erstellt und lokal gespeichert.");
  } catch (error) {
    setCharacterStatus(status, `Fehler: ${error.message}`, true);
  } finally {
    character.generating = false;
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
  const character = { id: crypto.randomUUID(), role, name: characterNameInput.value.trim() || role, prompt };
  characters.push(character);
  const characterCard = createCharacterCard(character);
  characterList.append(characterCard.card);
  characterForm.reset();
  updateCharacterFlow();
  void characterCard.generate();

  const nextRole = getNextCharacterRole();
  characterPromptInput.focus();
  setCharacterStatus(characterFormStatus, `${character.name} wird generiert. Als Nächstes: ${nextRole || "Hintergrund"}.`);
});

backgroundEditButton.addEventListener("click", () => {
  backgroundEditing = true;
  characterPromptInput.value = backgroundPrompt;
  updateCharacterFlow();
  characterPromptInput.focus();
});
