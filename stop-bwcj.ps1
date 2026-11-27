$ErrorActionPreference = 'Stop'
$BwcjFile = Join-Path $PSScriptRoot '.runtime\processes.json'
if (!(Test-Path -LiteralPath $BwcjFile)) { Write-Output 'No BWCJ process record.'; exit }
foreach ($BwcjRecord in @(Get-Content -LiteralPath $BwcjFile -Raw | ConvertFrom-Json)) {
    $BwcjProcess = Get-Process -Id $BwcjRecord.id -ErrorAction SilentlyContinue
    if ($BwcjProcess -and  $BwcjProcess.StartTime.ToUniversalTime().Ticks -eq [long]$BwcjRecord.ticks) {
        Stop-Process -Id $BwcjProcess.Id
    }
}
Remove-Item -LiteralPath $BwcjFile
Write-Output 'BWCJ processes stopped.'
