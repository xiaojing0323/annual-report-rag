$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'docker not found in PATH'
}

Write-Host '==> docker compose up --build -d'
docker compose up -d --build

Write-Host '==> waiting for /health'
$ok = $false
for ($i = 0; $i -lt 30; $i++) {
    try {
        $response = Invoke-WebRequest -Uri 'http://localhost:8000/health' -UseBasicParsing -TimeoutSec 3
        if ($response.StatusCode -eq 200) {
            $ok = $true
            break
        }
    } catch {
        Start-Sleep -Seconds 2
    }
}

if (-not $ok) {
    throw '/health did not return 200 within 60s; check: docker compose logs backend'
}

Write-Host 'frontend: http://localhost'
Write-Host 'backend:  http://localhost:8000  (docs: http://localhost:8000/docs)'
Write-Host 'qdrant:   http://localhost:6335'
