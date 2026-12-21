# Asset Generator

Hochschulprojekt: ein browserbasierter, lokal betriebener Generator für Pixel-Art-Game-Assets. **Ollama** (`gemma3:4b`) beschreibt die Figur; **ComfyUI** erzeugt ihre Sprites mit **IP-Adapter Plus SDXL** als Bildreferenz und **OpenPose-ControlNet SDXL** zur Posensteuerung. Keine LoRA erforderlich.

## Architektur

```
Frontend (Flask)  →  Backend (FastAPI)  →  Ollama gemma3:4b (Prompt) + ComfyUI (Bild)  →  PNG
```

1. Ollama übersetzt die Beschreibung einmal in kurze, unveränderliche Figurenmerkmale. Danach wird sein Modell aus dem Speicher entladen, damit ComfyUI den GPU-Speicher nutzen kann.
2. Der [Sprite-Workflow](workflow_sprites_api.json) erzeugt eine nach rechts gerichtete Seitenreferenz bei **1024 × 1024** mit einem vorgegebenen Skelett. Der vorhandene Checkpoint **Pixel Art Diffusion II ist SDXL**, auch ohne „XL“ im Dateinamen.
3. OpenCV erkennt die Figur in der Referenz und jedem Laufbild mit [IS-Net](https://github.com/danielgatis/rembg/releases/download/v0.0.0/isnet-general-use.onnx). Das Setup speichert das Modell lokal unter `.models/isnet-general-use.onnx` (ca. 176 MB). Bei bestehenden Installationen das Modell-Setup einmal erneut ausführen. Die Freistellung läuft lokal auf der CPU. IP-Adapter verwendet die freigestellte Seitenansicht auf Weiß als feste Referenz aller vier Laufbilder.
4. Jeder Frame erhält eine eigene, programmatisch gezeichnete OpenPose-Karte. ControlNet bestimmt die Körperhaltung; IP-Adapter führt Aussehen und Kleidung. Der Sampler beginnt mit einem leeren Latent, damit die Ausgangspose nicht durch klassisches Img2Img festgehalten wird.
5. Alle Animationsframes teilen Kamera, Leinwand, Checkpoint und Seed. Die Farben aller Sprites werden auf die 48-Farben-Palette der ersten Figur abgebildet. Hintergründe werden entfernt und die Ergebnisse erst **nach** der Generierung auf ein 64 × 64-Pixelraster gebracht (PNG-Vorschau: 512 × 512). Einzelne Posen werden nicht anhand ihrer Höhe neu skaliert; ein Ausfallschritt darf niedriger als der Stand sein.
6. Fast identische Laufbilder werden einmal mit stärkerer Posensteuerung wiederholt. Bleibt ein Duplikat bestehen, meldet die API einen Fehler. Dieser Pixelvergleich ist keine semantische Prüfung der Identität oder Animation.

Pro Charakter entstehen **nur fünf Sprites**: eine Seitenansicht nach rechts und vier Laufbilder. Stillstand, Kampf und weitere Blickrichtungen werden nicht generiert. Spielansicht und Blickrichtung haben keine Auswahlfelder. Es gibt keine zusätzlichen Exporte. Einzelassets und Hintergründe verwenden weiterhin [workflow_api.json](workflow_api.json).

### Laufende Dialogszene

1. Die vier Rollen und anschließend den Hintergrund beschreiben und generieren.
2. Unter der Animation **Stichwörter für den Dialog** eingeben, z. B. "verlorener Schatz, Streit über den Weg, Versöhnung".
3. **Dialog generieren und Szene starten** anklicken. Ollama erhält Stichwörter und Figurenbeschreibungen und schreibt 4-16 deutsche Sprecherzeilen.
4. Die Figuren laufen wiederholt von links nach rechts. Der Dialog bleibt auf der aktuellen Zeile, bis **Weiter**, **Enter** oder **Leertaste** bestätigt wird. Tastatureingaben in Formularfeldern werden nicht abgefangen.
5. Nach der letzten Zeile mit "Dialog beenden" abschließen. "Animation erneut abspielen" startet denselben Dialog von vorn; der Startknopf erzeugt einen neuen Dialog.

Die API `/generate-turnaround` liefert jetzt nur `right`, `walk_frames` (vier PNGs) und `ollama_prompt`. `/generate-dialogue` erwartet `keywords` und `characters` mit `name`/`description` und liefert geprüfte `lines` mit `speaker`/`text`. Es wird das bereits konfigurierte Ollama-Modell verwendet; kein zusätzliches Modell ist erforderlich.

Der Animationshintergrund wird als Panorama mit freier Bodenlinie generiert. Die vier Figuren laufen wiederholt von links nach rechts. Der Dialog erscheint als Sprechblase mit Sprechername über der sprechenden Figur und wartet auf Eingabe. Die Blase folgt der Figur und bleibt am Bildschirmrand lesbar.

## Externe Laufzeit-Tools

Diese Programme und Modelle müssen zusätzlich zu den Python-Paketen installiert bzw. gestartet werden:

- **Ollama** mit heruntergeladenem Modell `gemma3:4b` für die Prompt-Erweiterung.
- **ComfyUI** mit `Pixel Art Diffusion II.safetensors` unter `models/checkpoints` (oder einem kompatiblen **SDXL**-Checkpoint über `COMFY_CHECKPOINT`).
- Custom Nodes: [ComfyUI_IPAdapter_plus](https://github.com/cubiq/ComfyUI_IPAdapter_plus).
- Die folgenden drei Zusatzmodelle (zusammen ca. 5,9 GB):

| Modell | Datei / Ziel unter ComfyUI |
|---|---|
| [Xinsir OpenPose SDXL](https://huggingface.co/xinsir/controlnet-openpose-sdxl-1.0) | `models/controlnet/xinsir-openpose-sdxl-1.0.safetensors` |
| [IP-Adapter Plus SDXL ViT-H](https://huggingface.co/h94/IP-Adapter/tree/main/sdxl_models) | `models/ipadapter/ip-adapter-plus_sdxl_vit-h.safetensors` |
| [CLIP Vision ViT-H](https://huggingface.co/h94/IP-Adapter/tree/main/models/image_encoder) | `models/clip_vision/CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors` |

Das [Setup-Skript](setup_sprite_models.py) installiert die Custom-Nodes mit festgelegtem Git-Commit und lädt die Dateien mit SHA256-Prüfung herunter. Bereits passende Dateien werden übersprungen; abweichende vorhandene Dateien werden nicht überschrieben. OpenPose-Erkennung/DWPose ist nicht erforderlich: Die Skelettkarten werden direkt erzeugt. Die Posen sind für aufrecht stehende, zweibeinige Figuren ausgelegt. Kleidung, Waffen und Rückseiten können trotz Bildreferenz variieren; pixelgenaue Identität wird nicht garantiert.

## Einrichtung und Start (lokal)

Voraussetzungen: Python 3, Git, Ollama und eine lokale ComfyUI-Installation. Die API-Workflows sind bereits enthalten.

```powershell
\.\initial_setup.ps1
ollama pull gemma3:4b
\.\.venv\Scripts\python.exe .\setup_sprite_models.py --comfy-root "C:\Pfad\zu\ComfyUI"
```

Nach der Erstinstallation ComfyUI vollständig neu starten. Ollama (`127.0.0.1:11434`) und ComfyUI (`127.0.0.1:8188`) müssen laufen. Danach:

Die Erstinstallation erfolgt in dieser Reihenfolge: `initial_setup.ps1` erstellt die `.venv` und installiert die Python-Pakete; danach installiert `setup_sprite_models.py` innerhalb dieser `.venv` die ComfyUI-Nodes und Modelle.

```powershell
.\start.ps1          # Backend: Port 8000; Frontend: Port 5000
```

`http://127.0.0.1:8000/status` zeigt unter `sprite_pipeline.ready`, ob die benötigten Nodes und Modelle bereitstehen; `sprite_pipeline.missing` nennt fehlende Dateien. Auch „Verbindung prüfen“ in den Einstellungen prüft diese Voraussetzungen. Fehlende Adapter führen vor dem ersten Generierungsauftrag zu einem verständlichen Fehler; es gibt keinen stillen Rückfall auf unkontrolliertes Img2Img.

## Frontend-Deployment (optional, Render)

Die Flask-Oberfläche kann optional auf Render (`https://chaos-pt2r.onrender.com`) mit `gunicorn main:app --bind 0.0.0.0:$PORT` betrieben werden. Das Backend (`.\start.ps1`) läuft weiterhin lokal auf dem eigenen Rechner (CORS und Private-Network-Preflights für `RENDER_ORIGIN` sind aktiviert).

## Umgebungsvariablen (Backend)

| Variable | Standard | Bedeutung |
|---|---|---|
| `OLLAMA_URL` | `http://127.0.0.1:11434` | Lokaler Ollama-Server |
| `OLLAMA_MODEL` | `gemma3:4b` | Installiertes Ollama-Modell für die Prompt-Erweiterung |
| `COMFY_URL` | `http://127.0.0.1:8188` | Lokaler ComfyUI-Server |
| `COMFY_CHECKPOINT` | Checkpoint des jeweiligen Workflows | Optionaler Checkpoint-Override für beide Workflows |
| `COMFY_WORKFLOW` | `workflow_api.json` | Pfad zum exportierten ComfyUI-API-Workflow |
| `COMFY_IMG2IMG_WORKFLOW` | `workflow_img2img_api.json` | Legacy-Workflow, nur noch über `/status` geprüft |
| `COMFY_PROMPT_NODE_ID` | automatisch | ID des positiven `CLIPTextEncode`-Nodes |
| `COMFY_OUTPUT_NODE_ID` | automatisch | ID des `SaveImage`-Nodes |
| `COMFY_IMG2IMG_PROMPT_NODE_ID` | automatisch | ID des positiven Prompt-Nodes im Img2Img-Workflow |
| `COMFY_IMG2IMG_OUTPUT_NODE_ID` | automatisch | ID des `SaveImage`-Nodes im Img2Img-Workflow |
| `UI_ORIGINS` | lokal (Port 5000) + `https://chaos-pt2r.onrender.com` | Kommagetrennte erlaubte Browser-Origins |
| `BACKEND_URL` | leer | (Frontend) Backend-URL, die in das `backend-url`-Meta-Tag injiziert wird |

Das Backend hat keine Authentifizierung. Die CORS-Liste ist kein Ersatz für Zugriffsschutz. `/health` prüft nur die Erreichbarkeit von FastAPI; `/status` zeigt den Status von Ollama, ComfyUI und Workflow.

## Einstellungen und Workspace

Die Einstellungen werden lokal im Browser gespeichert. Eine leere Backend-URL greift auf die injizierte Backend-URL (bzw. lokale Erkennung) zurück. Basis- und Negativ-Prompt werden auf Charaktere angewendet; deren einfarbige Hintergründe werden entfernt. Der Hintergrund wird als vollständige Szene erhalten und nutzt eigene Landschafts-Prompts. Der API-Key ist ein Platzhalter für zukünftige Erweiterungen und wird für die lokale Pipeline nicht verwendet; er wird unverschlüsselt im localStorage gespeichert und nicht übertragen.

Die Workspace-Verwaltung verwendet IndexedDB `asset-generator`, Store `assets`, mit den Feldern `id`, `kind`, `name`, `characterId`, `view`, `prompt`, `generatedPrompt`, `createdAt`, `linkedAssetId` und `data` (Blob). Die fünf Sprites eines Charakters sind über `linkedAssetId` miteinander verknüpft. Ein JSON-Backup enthält gespeicherte Einstellungen und Assets, aber keinen API-Key und keine ungespeicherten Formularänderungen. Ein Import ersetzt nach Bestätigung Einstellungen und Assets. „Lokale Assets löschen“ leert nur den Asset-Store. Daten und Backups sind nicht verschlüsselt.
