# Asset Generator

Hochschulprojekt: ein browserbasierter, vollständig lokal betriebener Generator für Pixel-Art-Game-Assets (2D). Die Prompt-Erweiterung läuft lokal über **Ollama** (`gemma3:4b`) und die Bild-Erzeugung lokal über einen **ComfyUI-Workflow**.

## Architektur

```
Frontend (Flask)  →  Backend (FastAPI)  →  Ollama gemma3:4b (Prompt) + ComfyUI (Bild)  →  PNG
```

1. Die **Prompt-Erweiterung** läuft lokal über **Ollama** (`gemma3:4b`).
2. Die **Bild-Erzeugung** läuft lokal über **ComfyUI** (`workflow_api.json`).
3. Das Backend gibt das erzeugte PNG zurück und entfernt bei Bildern ohne Alpha-Kanal einen einfarbigen Hintergrund per Eck-Floodfill.

Die 3D-Konvertierung (2D → Minecraft-/Voxel-Assets) und der Asset-Verlauf sind als nächste Stufen vorgesehen, noch nicht implementiert.

## Einrichtung und Start (lokal)

Voraussetzungen: Python, Ollama (mit `gemma3:4b`) sowie eine lokale ComfyUI-Installation mit einem per **Save (API Format)** exportierten `workflow_api.json` im Projektverzeichnis. Diese installationsspezifische Datei wird nicht in Git gespeichert.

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

`http://127.0.0.1:8000/status` zeigt, ob Ollama, ComfyUI und `workflow_api.json` erreichbar bzw. gültig sind.

## Frontend-Deployment (optional, Render)

Die Flask-Oberfläche kann optional auf Render (`https://chaos-pt2r.onrender.com`) mit `gunicorn main:app --bind 0.0.0.0:$PORT` betrieben werden. Das Backend (`.\start.ps1`) läuft weiterhin lokal auf dem eigenen Rechner (CORS und Private-Network-Preflights für `RENDER_ORIGIN` sind aktiviert).

## Umgebungsvariablen (Backend)

| Variable | Standard | Bedeutung |
|---|---|---|
| `OLLAMA_URL` | `http://127.0.0.1:11434` | Lokaler Ollama-Server |
| `OLLAMA_MODEL` | `gemma3:4b` | Installiertes Ollama-Modell für die Prompt-Erweiterung |
| `COMFY_URL` | `http://127.0.0.1:8188` | Lokaler ComfyUI-Server |
| `COMFY_WORKFLOW` | `workflow_api.json` | Pfad zum exportierten ComfyUI-API-Workflow |
| `COMFY_PROMPT_NODE_ID` | automatisch | ID des positiven `CLIPTextEncode`-Nodes |
| `COMFY_OUTPUT_NODE_ID` | automatisch | ID des `SaveImage`-Nodes |
| `UI_ORIGINS` | lokal (Port 5000) + `https://chaos-pt2r.onrender.com` | Kommagetrennte erlaubte Browser-Origins |
| `BACKEND_URL` | leer | (Frontend) Backend-URL, die in das `backend-url`-Meta-Tag injiziert wird |

Das Backend hat keine Authentifizierung. Die CORS-Liste ist kein Ersatz für Zugriffsschutz. `/health` prüft nur die Erreichbarkeit von FastAPI; `/status` zeigt den Status von Ollama, ComfyUI und Workflow.

## Einstellungen und Workspace

Die Einstellungen werden lokal im Browser gespeichert. Eine leere Backend-URL greift auf die injizierte Backend-URL (bzw. lokale Erkennung) zurück; der Basis-Prompt wird an den optimierten Prompt angehängt. Der API-Key ist ein Platzhalter für zukünftige Erweiterungen und wird für die lokale Pipeline nicht verwendet; er wird unverschlüsselt im localStorage gespeichert und nicht übertragen.

Die Workspace-Verwaltung verwendet IndexedDB `asset-generator`, Store `assets`, mit den Feldern `id`, `kind`, `name`, `createdAt`, `linkedAssetId` und `data` (Blob). Ein JSON-Backup enthält gespeicherte Einstellungen und Assets, aber keinen API-Key und keine ungespeicherten Formularänderungen. Ein Import ersetzt nach Bestätigung Einstellungen und Assets. „Lokale Assets löschen“ leert nur den Asset-Store. Daten und Backups sind nicht verschlüsselt.
