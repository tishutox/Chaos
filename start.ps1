# Startet das lokale Backend (FastAPI, Port 8000). Ollama (gemma3:4b) und ComfyUI müssen separat laufen.
Set-Location $PSScriptRoot
if (-not (Test-Path .\workflow_api.json)) {
    Write-Warning "workflow_api.json fehlt. In ComfyUI 'Save (API Format)' wählen und die Datei hier ablegen."
}
if (-not (Test-Path .\workflow_sprites_api.json)) {
    Write-Warning "workflow_sprites_api.json fehlt. Der Referenz- und Posenworkflow wird fuer Charaktere benoetigt."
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

# Flask in einem eigenen, versteckten Prozess starten, damit Uvicorn das aktuelle
# Terminal fuer seine Ausgabe und zum Beenden mit Ctrl+C behalten kann.
$frontendListener = Get-NetTCPConnection -State Listen -LocalPort 5000 -ErrorAction SilentlyContinue
if (-not $frontendListener) {
    Start-Process -FilePath $python `
        -ArgumentList @("main.py") `
        -WorkingDirectory $PSScriptRoot `
        -WindowStyle Hidden
    Start-Sleep -Seconds 2
}

Write-Host "Frontend: http://127.0.0.1:5000"
Write-Host "Backend:  http://127.0.0.1:8000"

& $python -m uvicorn backend:app --host 0.0.0.0 --port 8000
