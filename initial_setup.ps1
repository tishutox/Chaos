# Erstinstallation der lokalen Python-Umgebung.
Set-Location $PSScriptRoot

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Host "Erstelle virtuelle Umgebung ..."
    py -3 -m venv (Join-Path $PSScriptRoot ".venv")
    if ($LASTEXITCODE -ne 0) {
        throw "Python konnte nicht gefunden werden. Bitte Python 3 installieren und 'py' verfuegbar machen."
    }
}

Write-Host "Installiere Python-Abhaengigkeiten ..."
& $python -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) {
    throw "pip konnte nicht aktualisiert werden."
}

& $python -m pip install -r (Join-Path $PSScriptRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    throw "Python-Abhaengigkeiten konnten nicht installiert werden."
}

Write-Host "Initiales Setup abgeschlossen."
Write-Host "Als naechstes ausfuehren:"
Write-Host "  .\.venv\Scripts\python.exe .\setup_sprite_models.py --comfy-root `"C:\Pfad\zu\ComfyUI`""
Write-Host "Danach ComfyUI neu starten und .\start.ps1 ausfuehren."
