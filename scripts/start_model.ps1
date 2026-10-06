param(
    [string]$OllamaExe = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe",
    [int]$Port = 11435,
    [ValidateSet("1.7b", "4b")][string]$Size = "1.7b"
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
New-Item -ItemType Directory -Path (Join-Path $Root "runtime") -Force | Out-Null
$ManifestName = if ($Size -eq "4b") { "manifest-4b.json" } else { "manifest.json" }
$ModelfileName = if ($Size -eq "4b") { "Modelfile-4b" } else { "Modelfile" }
$Manifest = Get-Content -LiteralPath (Join-Path $Root "models\$ManifestName") -Raw | ConvertFrom-Json
$ModelFile = Join-Path (Join-Path $Root "models") $Manifest.file
if (-not (Test-Path -LiteralPath $OllamaExe)) { throw "Ollama executable not found: $OllamaExe" }
if (-not (Test-Path -LiteralPath $ModelFile)) { throw "Download the official GGUF using scripts\download_model.py first." }
$Digest = (Get-FileHash -LiteralPath $ModelFile -Algorithm SHA256).Hash.ToLowerInvariant()
if ($Digest -ne $Manifest.sha256) { throw "Official weight SHA-256 mismatch. Refusing to load." }
$env:OLLAMA_HOST = "127.0.0.1:$Port"
$env:OLLAMA_MODELS = Join-Path $Root "models\ollama"
$env:OLLAMA_CONTEXT_LENGTH = "4096"
$env:OLLAMA_NUM_PARALLEL = "1"
$env:OLLAMA_MAX_LOADED_MODELS = "1"
$env:OLLAMA_NO_CLOUD = "1"
$env:OLLAMA_KEEP_ALIVE = "10m"
$BaseUrl = "http://127.0.0.1:$Port"
$Ready = $false
try {
    Invoke-RestMethod -Uri "$BaseUrl/api/version" -TimeoutSec 2 | Out-Null
    $Ready = $true
} catch { $Ready = $false }
if (-not $Ready) {
    $Process = Start-Process -FilePath $OllamaExe -ArgumentList "serve" -WindowStyle Hidden -PassThru `
        -WorkingDirectory $Root `
        -RedirectStandardOutput (Join-Path $Root "runtime\ollama.stdout.log") `
        -RedirectStandardError (Join-Path $Root "runtime\ollama.stderr.log")
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        if ($Process.HasExited) { throw "Ollama exited. See runtime\ollama.stderr.log" }
        try {
            Invoke-RestMethod -Uri "$BaseUrl/api/version" -TimeoutSec 2 | Out-Null
            $Ready = $true
            break
        } catch {}
    }
}
if (-not $Ready) { throw "Model server did not become ready." }
& $OllamaExe create $Manifest.model_name -f (Join-Path $Root "models\$ModelfileName")
if ($LASTEXITCODE -ne 0) { throw "Ollama model import failed." }
Write-Host "Official weights verified. Model: $($Manifest.model_name), endpoint: $BaseUrl"
