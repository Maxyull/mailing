# Lance l'interface web du mailing et ouvre le navigateur.
#   .\lancer.ps1              -> port 8770
#   .\lancer.ps1 -Port 8790   -> autre port
param(
    [int]$Port = 8770
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$url = "http://127.0.0.1:$Port"
Write-Host "Interface : $url" -ForegroundColor Cyan
Start-Process $url
python -m mailing web --port $Port
