$ErrorActionPreference = 'Stop'
$aiRoot = Split-Path -Parent $PSScriptRoot
$layout = Get-Content -LiteralPath (Join-Path $aiRoot 'layout.json') -Raw | ConvertFrom-Json
$runtime = [IO.Path]::GetFullPath((Join-Path $aiRoot $layout.runtime))
$pidFile = Join-Path $PSScriptRoot 'server.pid'
if (-not (Test-Path -LiteralPath $pidFile)) {
    Write-Output 'No managed Ollama PID recorded.'
    exit 0
}
$ownedId = [int](Get-Content -LiteralPath $pidFile -Raw)
$ownedProcess = Get-Process -Id $ownedId -ErrorAction SilentlyContinue
if (-not $ownedProcess) {
    Write-Output 'Managed Ollama is already stopped.'
    exit 0
}
if ($ownedProcess.Path -ne $runtime) {
    throw 'PID executable does not match the managed runtime. No process was stopped.'
}
try {
    $resident = Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/ps' -TimeoutSec 5
    foreach ($model in $resident.models) {
        $body = @{model=$model.name; keep_alive=0; stream=$false} | ConvertTo-Json -Compress
        Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:11434/api/generate' -Body $body -ContentType 'application/json' -TimeoutSec 15 | Out-Null
    }
} catch {
    Write-Output 'Unload request failed; stopping the owned server process.'
}
Stop-Process -Id $ownedId
Write-Output "Stopped managed Ollama (PID $ownedId). Model files are retained."
