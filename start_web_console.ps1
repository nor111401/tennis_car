$ErrorActionPreference = 'Stop'
$repository = $PSScriptRoot
$python = Join-Path $repository '.venv-yolo\Scripts\python.exe'
$logs = Join-Path $repository 'tmp'
if (-not (Test-Path -LiteralPath $python)) { throw 'Camera Python environment is missing.' }
$node = (Get-Command node -ErrorAction Stop).Source
New-Item -ItemType Directory -Force -Path $logs | Out-Null
function Test-ConsolePort([int]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try { $client.Connect('127.0.0.1', $Port); return $true }
    catch { return $false }
    finally { $client.Dispose() }
}
if (-not (Test-ConsolePort 9010)) {
    Start-Process -FilePath $python -WindowStyle Hidden -WorkingDirectory $repository -ArgumentList '-u -X utf8 external_camera_web.py --device CPU --input-size 1280 --confidence 0.50' -RedirectStandardOutput (Join-Path $logs 'web-camera-out.log') -RedirectStandardError (Join-Path $logs 'web-camera-err.log') | Out-Null
}
if (-not (Test-ConsolePort 4173)) {
    Start-Process -FilePath $node -WindowStyle Hidden -WorkingDirectory (Join-Path $repository 'control_terminal') -ArgumentList 'tools/serve.mjs' -RedirectStandardOutput (Join-Path $logs 'web-console-out.log') -RedirectStandardError (Join-Path $logs 'web-console-err.log') | Out-Null
}
Start-Process 'http://127.0.0.1:4173/?camera=external'
Write-Output 'Web console http://127.0.0.1:4173/?camera=external'
