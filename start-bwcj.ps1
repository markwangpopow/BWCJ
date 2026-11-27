$ErrorActionPreference = 'Stop'
$BwcjRoot = $PSScriptRoot
$BwcjRuntime = Join-Path $BwcjRoot '.runtime'
New-Item -ItemType Directory -Path $BwcjRuntime -Force | Out-Null
foreach ($BwcjPort in @(3018,8018)) {
    $BwcjListener = Get-NetTCPConnection -LocalPort $BwcjPort -State Listen -ErrorAction SilentlyContinue
    if ($BwcjListener) { throw "Port $BwcjPort is occupied. Existing processes were left running." }
}
$BwcjPython = Join-Path $BwcjRoot 'replen-svc\.venv\Scripts\python.exe'
$BwcjNode = (Get-Command node -ErrorAction Stop).Source
if (!(Test-Path -LiteralPath $BwcjPython)) { throw 'BWCJ Python environment is missing.' }
if (!(Test-Path -LiteralPath (Join-Path $BwcjRoot 'dist/index.html'))) { throw 'BWCJ frontend build is missing. Run npm run build first.' }
$BwcjApi = Start-Process -FilePath $BwcjPython -ArgumentList @('-m','uvicorn','app.bwcj.api:app','--host','127.0.0.1','--port','8018','--workers','1') -WorkingDirectory (Join-Path $BwcjRoot 'replen-svc') -RedirectStandardOutput (Join-Path $BwcjRuntime 'api.out.log') -RedirectStandardError (Join-Path $BwcjRuntime 'api.err.log') -PassThru -WindowStyle Hidden
try {
    $BwcjReady = $false
    for ($BwcjAttempt = 0; $BwcjAttempt -lt 30; $BwcjAttempt++) {
        Start-Sleep -Milliseconds 500
        if ($BwcjApi.HasExited) { throw 'BWCJ API stopped. Check .runtime/api.err.log.' }
        try { $BwcjHealth = Invoke-RestMethod 'http://127.0.0.1:8018/api/v1/health'; if ($BwcjHealth.application -eq 'BWCJ') {$BwcjReady=$true;break} } catch {}
    }
    if (!$BwcjReady) { throw 'BWCJ API health check timed out.' }
    # Windows venv launchers can delegate to a child Python process.
    $BwcjApiOwner = (Get-NetTCPConnection -LocalPort 8018 -State Listen | Select-Object -First 1).OwningProcess
    $BwcjApi = Get-Process -Id $BwcjApiOwner
    $BwcjWeb = Start-Process -FilePath $BwcjNode -ArgumentList @('node_modules/vite/bin/vite.js','preview','--host','127.0.0.1','--port','3018','--strictPort') -WorkingDirectory $BwcjRoot -RedirectStandardOutput (Join-Path $BwcjRuntime 'web.out.log') -RedirectStandardError (Join-Path $BwcjRuntime 'web.err.log') -PassThru -WindowStyle Hidden
    @(@{id=$BwcjApi.Id;ticks=$BwcjApi.StartTime.ToUniversalTime().Ticks},@{id=$BwcjWeb.Id;ticks=$BwcjWeb.StartTime.ToUniversalTime().Ticks}) | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $BwcjRuntime 'processes.json') -Encoding utf8
    Write-Output 'BWCJ ready: http://127.0.0.1:3018  API: 8018  Jedox: BWCJ'
} catch {
    if (!$BwcjApi.HasExited) { Stop-Process -Id $BwcjApi.Id }
    throw
}
