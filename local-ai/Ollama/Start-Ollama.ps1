$ErrorActionPreference = 'Stop'
$aiRoot = Split-Path -Parent $PSScriptRoot
$layout = Get-Content -LiteralPath (Join-Path $aiRoot 'layout.json') -Raw | ConvertFrom-Json
$runtime = [IO.Path]::GetFullPath((Join-Path $aiRoot $layout.runtime))
$models = [IO.Path]::GetFullPath((Join-Path $aiRoot $layout.models))
$logs = Join-Path $PSScriptRoot 'logs'
$pidFile = Join-Path $PSScriptRoot 'server.pid'
if (-not (Test-Path -LiteralPath $runtime -PathType Leaf)) {
    throw "Local Ollama runtime is missing: $runtime. This script does not download it."
}
New-Item -ItemType Directory -Path $models, $logs -Force | Out-Null
if (Test-Path -LiteralPath $pidFile) {
    $ownedId = [int](Get-Content -LiteralPath $pidFile -Raw)
    $ownedProcess = Get-Process -Id $ownedId -ErrorAction SilentlyContinue
    if ($ownedProcess -and $ownedProcess.Path -eq $runtime) {
        Write-Output "Ollama is already running (PID $ownedId)."
        exit 0
    }
}
if (Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue) {
    throw 'Port 11434 is in use by another service. No process was changed.'
}
$settings = @{
    OLLAMA_MODELS = $models
    OLLAMA_HOST = '127.0.0.1:11434'
    OLLAMA_NO_CLOUD = '1'
    OLLAMA_MAX_LOADED_MODELS = '1'
    OLLAMA_NUM_PARALLEL = '1'
    OLLAMA_KEEP_ALIVE = '5m'
    OLLAMA_CONTEXT_LENGTH = '16384'
}
$previous = @{}
try {
    foreach ($key in $settings.Keys) {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, $settings[$key], 'Process')
    }
    $ownedProcess = Start-Process -FilePath $runtime -ArgumentList 'serve' -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logs 'serve.stdout.log') -RedirectStandardError (Join-Path $logs 'serve.stderr.log')
} finally {
    foreach ($key in $previous.Keys) {
        if ($null -eq $previous[$key]) {
            Remove-Item -LiteralPath "Env:$key" -ErrorAction SilentlyContinue
        } else {
            [Environment]::SetEnvironmentVariable($key, $previous[$key], 'Process')
        }
    }
}
$ownedProcess.Id | Set-Content -LiteralPath $pidFile
Write-Output "Started local Ollama process (PID $($ownedProcess.Id)). Models: $models"
