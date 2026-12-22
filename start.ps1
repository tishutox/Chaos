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
    throw ".venv fehlt. Bitte zuerst .\initial_setup.ps1 ausfuehren."
}

$backendListeners = @(Get-NetTCPConnection -State Listen -LocalPort 8000 -ErrorAction SilentlyContinue)
$reuseBackend = $false
if ($backendListeners.Count -gt 0) {
    try {
        $api = Invoke-RestMethod -Uri "http://127.0.0.1:8000/openapi.json" -TimeoutSec 3 -ErrorAction Stop
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health" -TimeoutSec 3 -ErrorAction Stop
        $reuseBackend = $api.info.title -eq "Asset Generator Pipeline" -and $health.status -eq "ok"
    } catch {
        $reuseBackend = $false
    }
    if (-not $reuseBackend) {
        $owners = ($backendListeners.OwningProcess | Sort-Object -Unique) -join ", "
        throw "Port 8000 ist bereits belegt (PID: $owners). Dort antwortet kein aktives AssetForge-Backend."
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

if ($reuseBackend) {
    Write-Host "AssetForge-Backend laeuft bereits und wird weiterverwendet."
    return
}

& $python -m uvicorn backend:app --host 0.0.0.0 --port 8000
