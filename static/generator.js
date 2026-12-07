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
const replayAnimationButton = document.querySelector("#replay-animation");
const characterList = document.querySelector("#character-list");
const charactersPlaceholder = document.querySelector("#characters-placeholder");
const characters = [];
const characterRoles = ["Der Held", "Der Sidekick", "Der Schurke", "Der Comic Relief"];
const characterViews = [["front", "Vorne"], ["back", "Hinten"], ["left", "Links"], ["right", "Rechts"]];
const walkFrames = Array.from({ length: 4 }, (_, index) => [`walk_${index + 1}`, `Schritt ${index + 1}`]);
const combatFrames = Array.from({ length: 4 }, (_, index) => [`combat_${index + 1}`, `Kampf ${index + 1}`]);
const characterSpriteViews = [...characterViews, ...walkFrames, ...combatFrames];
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
      ? "Die Animation wird freigeschaltet, sobald Hintergrund, Richtungsansichten sowie Schritt- und Kampfanimationen bereit sind."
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
  if (nextRole) {
    const roleIndex = characterRoles.indexOf(nextRole);
    characterStep.textContent = `Charakter ${roleIndex + 1} von ${characterRoles.length}: ${nextRole}`;
    characterPromptLabel.textContent = `Beschreibung für ${nextRole}`;
    characterPromptInput.placeholder = "Zum Beispiel: Aussehen, Kleidung und besondere Merkmale";
    characterFieldNote.textContent = "Die Rollen werden der Reihe nach angelegt: Held, Sidekick, Schurke und Comic Relief.";
    characterSubmitLabel.textContent = roleIndex === characterRoles.length - 1
      ? "Letzte Rolle übernehmen und generieren"
      : "Rolle übernehmen, generieren und weiter";
    characterPromptInput.disabled = false;
    characterSubmitButton.disabled = false;
  } else if (!backgroundAsset || backgroundEditing) {
    characterStep.textContent = backgroundEditing ? "Hintergrund ändern" : "Letzte Eingabe: Hintergrund";
    characterPromptLabel.textContent = "Beschreibung des Hintergrunds";
    characterPromptInput.placeholder = "Zum Beispiel: pixel-art Waldlichtung mit einer alten Burg im Hintergrund";
    characterFieldNote.textContent = "Dieser Hintergrund wird für die Animation generiert und hinter die vier Charaktere gelegt.";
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
    image.onload = () => {
      URL.revokeObjectURL(url);
      resolve(image);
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
      throw new Error(`Richtungsansichten oder Animationsframes für ${role} fehlen.`);
    }
    const views = await Promise.all(characterSpriteViews.map(async ([view]) => [
      view,
      await loadCroppedSprite(character.assets[view]),
    ]));
    return [role, Object.fromEntries(views)];
  }));
  return Object.fromEntries(entries);
}

function animationEase(time, start, end) {
  const amount = Math.max(0, Math.min(1, (time - start) / (end - start)));
  return amount * amount * (3 - (2 * amount));
}

function loopingAnimationFrame(sprites, sequence, time) {
  const index = (Math.floor(time * 8) % 4) + 1;
  return sprites[`${sequence}_${index}`];
}

function timedAnimationFrame(sprites, sequence, time, start, end) {
  if (time < start || time >= end) return null;
  const progress = (time - start) / (end - start);
  const index = Math.min(4, Math.floor(progress * 4) + 1);
  return sprites[`${sequence}_${index}`];
}

function drawAnimationBackdrop(context, image) {
  const scale = Math.max(animationCanvas.width / image.naturalWidth, animationCanvas.height / image.naturalHeight);
  const width = image.naturalWidth * scale;
  const height = image.naturalHeight * scale;
  context.imageSmoothingEnabled = false;
  context.drawImage(image, (animationCanvas.width - width) / 2, (animationCanvas.height - height) / 2, width, height);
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

const storyDialogue = [
  { start: 0, end: 1.6, speaker: "Der Schurke", portrait: "left", text: "Diese Lichtung gehört jetzt mir!" },
  { start: 1.6, end: 2.9, speaker: "Der Held", portrait: "front", text: "Nicht, solange wir zusammenhalten." },
  { start: 2.9, end: 4.45, speaker: "Der Sidekick", portrait: "right", text: "Ich lenke ihn ab - jetzt, Held!" },
  { start: 4.45, end: 5.85, speaker: "Der Schurke", portrait: "left", text: "Was? Das war nicht Teil meines Plans!" },
  { start: 5.85, end: 7.35, speaker: "Der Comic Relief", portrait: "left", text: "War das so geplant? Ich glaube schon." },
  { start: 7.35, end: 9.2, speaker: "Der Held", portrait: "front", text: "Geschafft. Zusammen sind wir stark." },
];

function drawSceneHeader(context, time) {
  context.fillStyle = "rgba(14, 24, 39, .82)";
  context.fillRect(24, 18, 296, 34);
  context.fillStyle = "#e9c66e";
  context.fillRect(24, 18, 5, 34);
  context.fillStyle = "#fff4d6";
  context.font = "bold 15px monospace";
  context.textAlign = "left";
  context.fillText(time >= 7.35 ? "KAPITEL 01  /  SIEG" : "KAPITEL 01  /  DIE LICHTUNG", 42, 40);
}

function drawDialogueBox(context, cast, time) {
  const entry = storyDialogue.find(({ start, end }) => time >= start && time < end)
    || storyDialogue[storyDialogue.length - 1];
  const box = { x: 18, y: 418, width: 924, height: 110 };
  const portrait = cast[entry.speaker]?.[entry.portrait];

  context.save();
  context.fillStyle = "rgba(12, 20, 33, .94)";
  context.fillRect(box.x, box.y, box.width, box.height);
  context.lineWidth = 3;
  context.strokeStyle = "#e9c66e";
  context.strokeRect(box.x + 1.5, box.y + 1.5, box.width - 3, box.height - 3);
  context.lineWidth = 1;
  context.strokeStyle = "rgba(255, 255, 255, .55)";
  context.strokeRect(box.x + 8.5, box.y + 8.5, box.width - 17, box.height - 17);

  context.fillStyle = "#18283e";
  context.fillRect(36, 427, 72, 88);
  context.strokeStyle = "#e9c66e";
  context.strokeRect(36.5, 427.5, 71, 87);
  if (portrait) {
    context.imageSmoothingEnabled = false;
    context.drawImage(portrait, 42, 432, 60, 78);
  }

  context.font = "bold 16px monospace";
  context.textAlign = "left";
  const nameWidth = Math.min(250, context.measureText(entry.speaker).width + 24);
  context.fillStyle = "#e9c66e";
  context.fillRect(128, 402, nameWidth, 29);
  context.fillStyle = "#172338";
  context.fillText(entry.speaker, 140, 422);

  const visibleLength = Math.floor(Math.max(0, time - entry.start) * 38);
  const visibleText = entry.text.slice(0, visibleLength);
  const words = visibleText.split(/\s+/).filter(Boolean);
  const lines = [""];
  context.font = "17px monospace";
  for (const word of words) {
    const line = lines.length - 1;
    const candidate = lines[line] ? `${lines[line]} ${word}` : word;
    if (context.measureText(candidate).width > 770 && lines[line]) lines.push(word);
    else lines[line] = candidate;
  }
  context.fillStyle = "#f4f2e9";
  for (const [index, line] of lines.entries()) {
    context.fillText(line, 132, 462 + (index * 24));
  }
  if (visibleLength >= entry.text.length && Math.floor(time * 3) % 2 === 0) {
    context.fillStyle = "#e9c66e";
    context.fillText("▼", 905, 506);
  }
  context.restore();
}

function drawDustPuffs(context, x, ground, time, offset = 0) {
  context.save();
  context.fillStyle = "#ead8b2";
  for (let index = 0; index < 4; index += 1) {
    const phase = ((time * 4.5) + (index * 0.25) + offset) % 1;
    const size = 8 - (phase * 4);
    context.globalAlpha = (1 - phase) * 0.55;
    context.fillRect(x - 20 - (phase * 28), ground - 4 - (phase * 15), size, size * 0.65);
  }
  context.restore();
}

function drawCombatImpact(context, x, y, time) {
  const progress = Math.max(0, Math.min(1, (time - 4.45) / 0.7));
  const opacity = 1 - progress;
  context.save();
  context.globalAlpha = opacity;
  context.lineWidth = 4;
  context.strokeStyle = "#fff1bd";
  context.beginPath();
  context.ellipse(x, y + 20, 16 + (progress * 66), 7 + (progress * 22), 0, 0, Math.PI * 2);
  context.stroke();
  context.strokeStyle = "#e9b94e";
  context.lineWidth = 3;
  context.beginPath();
  context.moveTo(x - 46, y + 37);
  context.quadraticCurveTo(x - 2, y - 30, x + 44, y - 8);
  context.stroke();
  context.restore();
}

function drawStoryFrame(sprites, time) {
  const context = animationCanvas.getContext("2d");
  if (!context) throw new Error("Animations-Canvas ist nicht verfügbar.");
  const cast = sprites.characters;
  const sidekick = cast["Der Sidekick"];
  const hero = cast["Der Held"];
  const villain = cast["Der Schurke"];
  const comicRelief = cast["Der Comic Relief"];
  const ground = animationCanvas.height * 0.71;
  const sidekickHelp = animationEase(time, 0.9, 2.4);
  const heroCharge = animationEase(time, 2.4, 3.8);
  const villainApproach = animationEase(time, 0.7, 2.6);
  const comicApproach = animationEase(time, 1.2, 2.8);
  const villainFall = animationEase(time, 4.9, 5.7);
  const comicFall = animationEase(time, 6.8, 7.5);
  const sidekickX = 105 + (sidekickHelp * 170);
  const heroX = 285 + (heroCharge * 245);
  const villainX = 760 - (villainApproach * 125);
  const comicX = 895 - (comicApproach * 50);
  const heroJump = time >= 3.9 && time <= 4.8
    ? Math.sin(((time - 3.9) / 0.9) * Math.PI) * 46
    : 0;
  const sidekickWalking = time >= 0.9 && time < 2.4;
  const heroWalking = time >= 2.4 && time < 3.8;
  const villainWalking = time >= 0.7 && time < 2.6;
  const comicWalking = time >= 1.2 && time < 2.8;
  const sidekickCombat = timedAnimationFrame(sidekick, "combat", time, 3.6, 5.5);
  const heroCombat = timedAnimationFrame(hero, "combat", time, 3.8, 5.6);
  const villainCombat = timedAnimationFrame(villain, "combat", time, 3.5, 5.4);
  const comicCombat = timedAnimationFrame(comicRelief, "combat", time, 6.6, 7.5);
  const sidekickSprite = sidekickCombat || (time >= 5.5 ? sidekick.combat_4
    : sidekickWalking ? loopingAnimationFrame(sidekick, "walk", time - 0.5)
      : sidekick.right);
  const heroSprite = heroCombat || (time >= 5.6 ? hero.combat_4
    : heroWalking ? loopingAnimationFrame(hero, "walk", time - 2.0)
      : hero.front);
  const villainSprite = villainCombat || (time >= 5.4 ? villain.combat_4
    : villainWalking ? loopingAnimationFrame(villain, "walk", time - 0.5)
      : villain.left);
  const comicSprite = comicCombat || (time >= 7.5 ? comicRelief.combat_4
    : comicWalking ? loopingAnimationFrame(comicRelief, "walk", time - 1.0)
      : comicRelief.left);
  const villainFlip = villainWalking && !villainCombat;

  const impactShake = Math.max(0, 1 - (Math.abs(time - 4.55) / 0.16));
  const villainGround = ground + (villainFall * 18);
  const comicGround = ground + (comicFall * 18);
  context.save();
  context.translate(Math.sin(time * 190) * impactShake * 4, Math.cos(time * 160) * impactShake * 2);
  drawAnimationBackdrop(context, sprites.background);
  if (sidekickWalking) drawDustPuffs(context, sidekickX, ground, time);
  if (heroWalking) drawDustPuffs(context, heroX, ground, time, 0.2);
  if (villainWalking) drawDustPuffs(context, villainX, ground, time, 0.4);
  if (comicWalking) drawDustPuffs(context, comicX, ground, time, 0.6);
  drawGroundShadow(context, sidekickSprite, sidekickX, ground, 145);
  drawGroundShadow(context, heroSprite, heroX, ground - heroJump, 160);
  drawGroundShadow(context, villainSprite, villainX, villainGround, 150);
  drawGroundShadow(context, comicSprite, comicX + (comicFall * 16), comicGround, 135);
  drawAnimationSprite(context, sidekickSprite, sidekickX, ground, 145);
  drawAnimationSprite(context, heroSprite, heroX, ground - heroJump, 160);
  drawAnimationSprite(
    context,
    villainSprite,
    villainX,
    villainGround,
    150,
    villainFall * (Math.PI / 2),
    villainFlip,
  );
  drawAnimationSprite(
    context,
    comicSprite,
    comicX + (comicFall * 16),
    comicGround,
    135,
    comicFall * (Math.PI / 2),
  );
  if (time >= 4.45 && time <= 5.15) {
    drawCombatImpact(context, (heroX + villainX) / 2, ground - 115 - heroJump, time);
  }
  if (time >= 7.25 && time <= 8) drawDustPuffs(context, comicX + 16, ground, time, 0.3);
  context.restore();
  drawSceneHeader(context, time);
  drawDialogueBox(context, cast, time);
}

function playStoryAnimation(sprites) {
  if (animationFrameId !== null) cancelAnimationFrame(animationFrameId);
  const startedAt = performance.now();
  const duration = 9.2;
  animationOutput.hidden = false;
  const render = (now) => {
    const elapsed = Math.min(duration, (now - startedAt) / 1000);
    drawStoryFrame(sprites, elapsed);
    if (elapsed < duration) {
      animationFrameId = requestAnimationFrame(render);
    } else {
      animationFrameId = null;
      setCharacterStatus(animationStatus, "Animation fertig. Du kannst sie erneut abspielen.");
    }
  };
  animationFrameId = requestAnimationFrame(render);
}

async function generateStoryAnimation() {
  animationGenerating = true;
  generateAnimationButton.disabled = true;
  setCharacterStatus(animationStatus, "Die vier Ansichten jeder Rolle werden für die Animation vorbereitet.");
  try {
    const [charactersSprites, background] = await Promise.all([
      prepareAnimationSprites(),
      loadImageFromBlob(backgroundAsset),
    ]);
    animationSprites = { characters: charactersSprites, background };
    animationOutput.hidden = false;
    setCharacterStatus(animationStatus, "Die Animation wird abgespielt.");
    playStoryAnimation(animationSprites);
  } catch (error) {
    setCharacterStatus(animationStatus, `Animation fehlgeschlagen: ${error.message}`, true);
  } finally {
    animationGenerating = false;
    updateAnimationAvailability();
  }
}

generateAnimationButton.addEventListener("click", () => { void generateStoryAnimation(); });
replayAnimationButton.addEventListener("click", () => {
  if (!animationSprites) return;
  setCharacterStatus(animationStatus, "Die Animation wird abgespielt.");
  playStoryAnimation(animationSprites);
});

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
  generateButton.innerHTML = "Alle 12 Sprites erneut generieren <span aria-hidden=\"true\">→</span>";
  const status = document.createElement("p");
  status.className = "character-status";
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  promptInput.addEventListener("input", () => {
    character.prompt = promptInput.value;
    if (character.assets) {
      character.assets = null;
      updateAnimationAvailability();
      setCharacterStatus(status, "Beschreibung geändert. Bitte alle Richtungs- und Animationssprites erneut generieren.");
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
  for (const [titleText, frames] of [["Schrittanimation", walkFrames], ["Kampfanimation", combatFrames]]) {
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
  setCharacterStatus(status, "Frontsprite wird erzeugt; die übrigen 11 Ansichten und Animationsframes folgen per Image-to-Image. Das dauert einige Minuten …");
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
    if (!Array.isArray(turnaround.walk_frames) || turnaround.walk_frames.length !== walkFrames.length ||
        !Array.isArray(turnaround.combat_frames) || turnaround.combat_frames.length !== combatFrames.length) {
      throw new Error("ComfyUI hat nicht alle Schritt- und Kampfanimationsframes zurückgegeben.");
    }
    const assets = Object.fromEntries(characterViews.map(([view]) => [
      view,
      pngBlobFromBase64(turnaround[view]),
    ]));
    for (const [index, [view]] of walkFrames.entries()) {
      assets[view] = pngBlobFromBase64(turnaround.walk_frames[index]);
    }
    for (const [index, [view]] of combatFrames.entries()) {
      assets[view] = pngBlobFromBase64(turnaround.combat_frames[index]);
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
    setCharacterStatus(status, "Richtungsansichten, Schritt- und Kampfanimation erstellt und lokal gespeichert.");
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
      role ? "Bitte eine Beschreibung für diese Rolle eingeben." : "Bitte eine Beschreibung für den Hintergrund eingeben.",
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
