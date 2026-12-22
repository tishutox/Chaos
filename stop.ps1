[CmdletBinding(SupportsShouldProcess)]
param()

# Nur Instanzen dieser Installation beenden, keine Prozesse anhand des Ports.
$pythonPath = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$escapedPath = [regex]::Escape($pythonPath)
$appCommand = '^(?:"{0}"|{0})\s+(?:main\.py|-m\s+uvicorn\s+backend:app(?:\s+.*)?)\s*$' -f $escapedPath

$appProcesses = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction Stop |
    Where-Object { $_.CommandLine -match $appCommand } |
    Sort-Object -Property ProcessId)

if ($appProcesses.Count -eq 0) {
    Write-Host "AssetForge laeuft nicht."
    return
}

foreach ($appProcess in $appProcesses) {
    $current = Get-CimInstance Win32_Process -Filter "ProcessId = $($appProcess.ProcessId)" -ErrorAction Stop
    if ($current -and $current.CreationDate -eq $appProcess.CreationDate -and
        $current.CommandLine -match $appCommand -and
        $PSCmdlet.ShouldProcess("AssetForge PID $($current.ProcessId)", "Prozess beenden")) {
        Stop-Process -Id $current.ProcessId -ErrorAction Stop
        Write-Host "AssetForge-Prozess $($current.ProcessId) beendet."
    }
}
