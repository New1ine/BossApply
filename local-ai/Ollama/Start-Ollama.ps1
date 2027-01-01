$ErrorActionPreference = 'Stop'
$aiRoot = Split-Path -Parent $PSScriptRoot
$layout = Get-Content -LiteralPath (Join-Path $aiRoot 'layout.json') -Raw | ConvertFrom-Json
$runtime = [IO.Path]::GetFullPath((Join-Path $aiRoot $layout.runtime))
$models = [IO.Path]::GetFullPath((Join-Path $aiRoot $layout.models))
$logs = Join-Path $PSScriptRoot 'logs'
$pidFile = Join-Path $PSScriptRoot 'server.pid'
$proxyFile = Join-Path $PSScriptRoot 'server.proxy'
if (-not (Test-Path -LiteralPath $runtime -PathType Leaf)) {
    throw "Local Ollama runtime is missing: $runtime. This script does not download it."
}
New-Item -ItemType Directory -Path $models, $logs -Force | Out-Null

function Normalize-ProxyUrl([string]$raw) {
    $v = ($raw -as [string]).Trim()
    if (-not $v) { return '' }
    if ($v -notmatch '^[a-zA-Z][a-zA-Z0-9+.-]*://') {
        return "http://$v"
    }
    return $v
}

function Get-EffectiveProxy {
    $http = Normalize-ProxyUrl ([Environment]::GetEnvironmentVariable('HTTP_PROXY', 'Process'))
    if (-not $http) { $http = Normalize-ProxyUrl ([Environment]::GetEnvironmentVariable('http_proxy', 'Process')) }
    $https = Normalize-ProxyUrl ([Environment]::GetEnvironmentVariable('HTTPS_PROXY', 'Process'))
    if (-not $https) { $https = Normalize-ProxyUrl ([Environment]::GetEnvironmentVariable('https_proxy', 'Process')) }
    if (-not $http -and -not $https) {
        try {
            $inet = Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction SilentlyContinue
            if ($inet -and $inet.ProxyEnable -eq 1 -and $inet.ProxyServer) {
                $server = [string]$inet.ProxyServer
                if ($server -match '=') {
                    foreach ($entry in ($server -split ';')) {
                        $parts = $entry -split '=', 2
                        if ($parts.Count -eq 2) {
                            $scheme = $parts[0].Trim().ToLowerInvariant()
                            $addr = Normalize-ProxyUrl $parts[1]
                            if ($scheme -eq 'http' -and -not $http) { $http = $addr }
                            if ($scheme -eq 'https' -and -not $https) { $https = $addr }
                        }
                    }
                    if (-not $https -and $http) { $https = $http }
                    if (-not $http -and $https) { $http = $https }
                } else {
                    $addr = Normalize-ProxyUrl $server
                    $http = $addr
                    $https = $addr
                }
            }
        } catch {
            # Ignore registry read errors and fall back to direct connection.
        }
    }
    return @{ http = $http; https = $https }
}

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
$proxy = Get-EffectiveProxy
$noProxy = [Environment]::GetEnvironmentVariable('NO_PROXY', 'Process')
$requiredNoProxy = @('127.0.0.1', 'localhost', '::1')
$noProxyList = @()
if ($noProxy) {
    $noProxyList += ($noProxy -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}
foreach ($hostItem in $requiredNoProxy) {
    if ($noProxyList -notcontains $hostItem) { $noProxyList += $hostItem }
}
$noProxyValue = ($noProxyList -join ',')
$settings = @{
    OLLAMA_MODELS = $models
    OLLAMA_HOST = '127.0.0.1:11434'
    OLLAMA_NO_CLOUD = '1'
    OLLAMA_MAX_LOADED_MODELS = '1'
    OLLAMA_NUM_PARALLEL = '1'
    OLLAMA_KEEP_ALIVE = '5m'
    OLLAMA_CONTEXT_LENGTH = '16384'
    OLLAMA_FLASH_ATTENTION = '1'
    OLLAMA_KV_CACHE_TYPE = 'q8_0'
    LLAMA_ARG_CACHE_RAM = '512'
    NO_PROXY = $noProxyValue
}
if ($proxy.http) {
    $settings['HTTP_PROXY'] = $proxy.http
}
if ($proxy.https) {
    $settings['HTTPS_PROXY'] = $proxy.https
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
$proxySig = if ($proxy.http -or $proxy.https) { "http=$($proxy.http);https=$($proxy.https)" } else { '' }
Set-Content -LiteralPath $proxyFile -Value $proxySig -NoNewline
Write-Output "Started local Ollama process (PID $($ownedProcess.Id)). Models: $models"
