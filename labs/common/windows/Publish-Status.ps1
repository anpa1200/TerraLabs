param([string]$BootstrapError = '')
$ErrorActionPreference = 'Stop'
$root = 'C:\ProgramData\RangeLab'
$settings = Get-Content "$root\settings.json" -Raw | ConvertFrom-Json
$aws = 'C:\Program Files\Amazon\AWSCLIV2\aws.exe'
$env:AWS_DEFAULT_REGION = $settings.region
$env:AWS_PAGER = ''
$status = @{lab_id=$settings.lab_id; timestamp=(Get-Date).ToUniversalTime().ToString('o'); status='configuring'; host=$env:COMPUTERNAME}
try {
    $defender = Get-MpComputerStatus
    $status.defender = @{antivirus_enabled=$defender.AntivirusEnabled; realtime_enabled=$defender.RealTimeProtectionEnabled; signatures_updated=$defender.AntivirusSignatureLastUpdated.ToUniversalTime().ToString('o'); signature_version=$defender.AntivirusSignatureVersion}
    $status.sysmon_running = [bool](Get-Service Sysmon64,Sysmon -ErrorAction SilentlyContinue | Where-Object Status -eq Running)
    $status.fluent_bit_running = (Get-Service fluent-bit -ErrorAction SilentlyContinue).Status -eq 'Running'
    if (Test-Path "$root\coverage.json") { $status.coverage = Get-Content "$root\coverage.json" -Raw | ConvertFrom-Json }
    if ($status.defender.antivirus_enabled -and $status.defender.realtime_enabled -and $status.sysmon_running -and $status.fluent_bit_running -and $status.coverage) {
        $status.status = if (@($status.coverage.warnings).Count -eq 0) { 'ready' } else { 'degraded' }
    }
    if ($BootstrapError) { $status.status = 'failed'; $status.error = $BootstrapError }
} catch { $status.status = 'failed'; $status.error = $_.Exception.Message }
$json = $status | ConvertTo-Json -Depth 8 -Compress
[IO.File]::WriteAllText("$root\status.json", $json, [Text.UTF8Encoding]::new($false))
# A small health stream travels through Fluent Bit as well as the separate bootstrap report.
if ((Test-Path "$root\health.ndjson") -and (Get-Item "$root\health.ndjson").Length -gt 5MB) { Move-Item "$root\health.ndjson" "$root\health.ndjson.1" -Force }
[IO.File]::AppendAllText("$root\health.ndjson", $json + "`n", [Text.UTF8Encoding]::new($false))
& $aws s3 cp "$root\status.json" "s3://$($settings.bucket)/status/windows.json" --only-show-errors
if ($LASTEXITCODE -ne 0) { throw 'Cannot publish endpoint readiness report' }
