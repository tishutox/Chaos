# Startet das lokale Backend (FastAPI, Port 8000). Ollama (gemma3:4b) und ComfyUI müssen separat laufen.
Set-Location $PSScriptRoot
if (-not (Test-Path .\workflow_api.json)) {
    Write-Warning "workflow_api.json fehlt. In ComfyUI 'Save (API Format)' wählen und die Datei hier ablegen."
}
if (-not (Test-Path .\workflow_img2img_api.json)) {
    Write-Warning "workflow_img2img_api.json fehlt. Der Img2Img-Workflow wird für die Sprite-Ansichten benötigt."
}

$python = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Warning ".venv fehlt; virtuelle Umgebung wird erstellt."
    py -3 -m venv .venv
    if ($LASTEXITCODE -ne 0) {
        throw "Python konnte nicht gefunden werden. Bitte Python 3 installieren und 'py' verfugbar machen."
    }
    & .\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
    if ($LASTEXITCODE -ne 0) {
        throw "Python-Abhangigkeiten konnten nicht installiert werden."
    }
}

& $python -m uvicorn backend:app --host 0.0.0.0 --port 8000
