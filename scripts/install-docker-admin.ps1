# Eenmalig, als beheerder: WSL2 + Docker Desktop installeren voor n8n.
# Gestart door Claude met jouw akkoord (2026-12-09). Log: data\install-docker.log
$log = Join-Path $PSScriptRoot "..\data\install-docker.log"
New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
Start-Transcript -Path $log -Force | Out-Null

Write-Host "== 1/2 WSL2 installeren ==" -ForegroundColor Cyan
wsl.exe --install --no-distribution
Write-Host "WSL exitcode: $LASTEXITCODE"

Write-Host "== 2/2 Docker Desktop installeren ==" -ForegroundColor Cyan
winget install --id Docker.DockerDesktop -e --accept-source-agreements --accept-package-agreements --disable-interactivity
Write-Host "Docker exitcode: $LASTEXITCODE"

Write-Host ""
Write-Host "KLAAR. Herstart je pc om WSL2 te activeren. Daarna start Docker Desktop vanzelf of via het Startmenu." -ForegroundColor Green
Stop-Transcript | Out-Null
Read-Host "Druk op Enter om dit venster te sluiten"
