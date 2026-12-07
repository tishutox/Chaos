# Asset Generator

Hochschulprojekt: ein browserbasierter, vollständig lokal betriebener Generator für Pixel-Art-Game-Assets (2D). Die Prompt-Erweiterung läuft lokal über **Ollama** (`gemma3:4b`) und die Bild-Erzeugung lokal über getrennte **ComfyUI-Workflows** für Text-to-Image und Image-to-Image.

## Architektur

```
Frontend (Flask)  →  Backend (FastAPI)  →  Ollama gemma3:4b (Prompt) + ComfyUI (Bild)  →  PNG
```

1. Die **Prompt-Erweiterung** läuft lokal über **Ollama** (`gemma3:4b`).
2. Die **Bild-Erzeugung** läuft lokal über ComfyUI: `workflow_api.json` für Text-to-Image und `workflow_img2img_api.json` für Img2Img.
3. Der Generator fragt die Rollen nacheinander ab: Der Held, Der Sidekick, Der Schurke und Der Comic Relief. Pro Rolle wird das Frontsprite per Text-to-Image erstellt. Die restlichen Richtungsansichten und je vier Frames für Schritt- und Kampfanimation werden per Image-to-Image erstellt. Die Walk- und Kampfsequenzen verwenden jeweils das vorherige Frame als Referenz, damit die Figur konsistent bleibt; jede Ausgabe erhält einen eigenen Seed. Mehrfigurige Aktionsprompts werden vermieden.
4. Die Img2Img-Ausgaben nutzen stärkere Pose-Änderungen und pose-spezifische Prompts, während Ollama nur die unveränderlichen Charaktermerkmale beschreibt. Das Backend gibt das erzeugte PNG zurück und entfernt einfarbige, randverbundene Hintergründe sowie breite uniforme Bodenbänder algorithmisch.

Der Animationshintergrund wird als zurückgezogene Panoramaansicht mit einer freien, ebenen Spielfläche im unteren Drittel angefordert und mit 1024 × 576 Pixeln (SD, 128 × 72 Pixelraster) oder 1536 × 864 Pixeln (SDXL, 192 × 108 Pixelraster) ausgegeben. Die Canvas-Animation richtet Figuren und Schatten auf dieser Bodenlinie aus, erzählt den Kampf mit Dialogboxen und nutzt Schritt- sowie Kampfsequenzen für alle vier Rollen. Die 3D-Konvertierung (2D → Minecraft-/Voxel-Assets) ist noch nicht implementiert.

## Externe Laufzeit-Tools

Diese Programme und Modelle müssen zusätzlich zu den Python-Paketen installiert bzw. gestartet werden:

- **Ollama** mit heruntergeladenem Modell `gemma3:4b` für die Prompt-Erweiterung.
- **ComfyUI** mit aktivierter lokaler HTTP-API und `pixelartspritediffusion.safetensors` unter `ComfyUI/models/checkpoints`. Standardmäßig wird der im jeweiligen Workflow eingetragene Checkpoint verwendet.
- Einen `workflow_api.json`-Text-to-Image-Workflow sowie den separaten `workflow_img2img_api.json`-Workflow im API-Format. Der T2I-Workflow benötigt `CheckpointLoaderSimple`, `KSampler`, `CLIPTextEncode`, `EmptyLatentImage`, `VAEDecode`, `ImageScale` und `SaveImage`; der Img2Img-Workflow zusätzlich fest verbundene `LoadImage`- und `VAEEncode`-Nodes.

Der separate Img2Img-Workflow enthält bereits die verbundenen Core-Nodes `LoadImage → VAEEncode → KSampler`. Das Backend setzt darin nur Eingabebild, Prompts, Seed und Sampling-Werte; es baut keine Nodes zur Laufzeit ein. Es werden keine Custom-Nodes benötigt. Python-Abhängigkeiten stehen in `requirements.txt`; ComfyUI, Ollama und deren Modelle werden separat installiert.

## Einrichtung und Start (lokal)

Voraussetzungen: Python 3, die oben genannten externen Laufzeit-Tools und eine lokale ComfyUI-Installation. `workflow_api.json` ist der per **Save (API Format)** exportierte Text-to-Image-Workflow; `workflow_img2img_api.json` ist der separate Img2Img-Workflow im API-Format. Passe den zweiten Workflow an deinen Checkpoint an, falls du andere Einstellungen oder Nodes verwendest.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
ollama pull gemma3:4b
```

Ollama (`127.0.0.1:11434`) und ComfyUI (`127.0.0.1:8188`) starten, danach Backend und Frontend in zwei Terminals starten:

```powershell
.\start.ps1          # FastAPI-Backend auf Port 8000
python main.py       # Flask-Frontend auf Port 5000
```

`http://127.0.0.1:8000/status` zeigt den Status beider Workflows (`workflow` und `img2img_workflow`) sowie Ollama und ComfyUI.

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
| `COMFY_IMG2IMG_WORKFLOW` | `workflow_img2img_api.json` | Separater Img2Img-API-Workflow |
| `COMFY_PROMPT_NODE_ID` | automatisch | ID des positiven `CLIPTextEncode`-Nodes |
| `COMFY_OUTPUT_NODE_ID` | automatisch | ID des `SaveImage`-Nodes |
| `COMFY_IMG2IMG_PROMPT_NODE_ID` | automatisch | ID des positiven Prompt-Nodes im Img2Img-Workflow |
| `COMFY_IMG2IMG_OUTPUT_NODE_ID` | automatisch | ID des `SaveImage`-Nodes im Img2Img-Workflow |
| `UI_ORIGINS` | lokal (Port 5000) + `https://chaos-pt2r.onrender.com` | Kommagetrennte erlaubte Browser-Origins |
| `BACKEND_URL` | leer | (Frontend) Backend-URL, die in das `backend-url`-Meta-Tag injiziert wird |

Das Backend hat keine Authentifizierung. Die CORS-Liste ist kein Ersatz für Zugriffsschutz. `/health` prüft nur die Erreichbarkeit von FastAPI; `/status` zeigt den Status von Ollama, ComfyUI und Workflow.

## Einstellungen und Workspace

Die Einstellungen werden lokal im Browser gespeichert. Eine leere Backend-URL greift auf die injizierte Backend-URL (bzw. lokale Erkennung) zurück. Basis- und Negativ-Prompt werden auf Charaktere angewendet; deren einfarbige Hintergründe werden entfernt. Der Hintergrund wird als vollständige Szene erhalten und nutzt eigene Landschafts-Prompts. Der API-Key ist ein Platzhalter für zukünftige Erweiterungen und wird für die lokale Pipeline nicht verwendet; er wird unverschlüsselt im localStorage gespeichert und nicht übertragen.

Die Workspace-Verwaltung verwendet IndexedDB `asset-generator`, Store `assets`, mit den Feldern `id`, `kind`, `name`, `characterId`, `view`, `prompt`, `generatedPrompt`, `createdAt`, `linkedAssetId` und `data` (Blob). Die vier Ansichten eines Charakters sind über `linkedAssetId` miteinander verknüpft. Ein JSON-Backup enthält gespeicherte Einstellungen und Assets, aber keinen API-Key und keine ungespeicherten Formularänderungen. Ein Import ersetzt nach Bestätigung Einstellungen und Assets. „Lokale Assets löschen“ leert nur den Asset-Store. Daten und Backups sind nicht verschlüsselt.
