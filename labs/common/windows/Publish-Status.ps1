param([string]$BootstrapError = '')
$ErrorActionPreference = 'Stop'
$root = 'C:\ProgramData\RangeLab'
$settings = Get-Content "$root\settings.json" -Raw | ConvertFrom-Json
$aws = 'C:\Program Files\Amazon\AWSCLIV2\aws.exe'
$env:AWS_DEFAULT_REGION = $settings.region
$env:AWS_PAGER = ''
. "$PSScriptRoot\Telemetry-Common.ps1"
$status = @{lab_id=$settings.lab_id; timestamp=(Get-Date).ToUniversalTime().ToString('o'); status='configuring'; host=$env:COMPUTERNAME}
if (-not $BootstrapError -and (Test-Path "$root\bootstrap-error.txt")) {
    $BootstrapError = [IO.File]::ReadAllText("$root\bootstrap-error.txt")
}
try {
    if (Test-Path "$root\setup-stage.txt") { $status.stage = [IO.File]::ReadAllText("$root\setup-stage.txt") }
    if (Test-Path "$root\setup-stage.json") { $status.setup_progress = Get-Content "$root\setup-stage.json" -Raw | ConvertFrom-Json }
    $defender = Get-MpComputerStatus
    $status.defender = @{antivirus_enabled=$defender.AntivirusEnabled; realtime_enabled=$defender.RealTimeProtectionEnabled; signatures_updated=$defender.AntivirusSignatureLastUpdated.ToUniversalTime().ToString('o'); signature_version=$defender.AntivirusSignatureVersion}
    $status.sysmon_running = [bool](Get-Service Sysmon64,Sysmon -ErrorAction SilentlyContinue | Where-Object Status -eq Running)
    $status.fluent_bit_running = (Get-Service fluent-bit -ErrorAction SilentlyContinue).Status -eq 'Running'
    if (Test-Path "$root\coverage.json") { $status.coverage = Get-Content "$root\coverage.json" -Raw | ConvertFrom-Json }
    if ($status.defender.antivirus_enabled -and $status.defender.realtime_enabled -and $status.sysmon_running -and $status.fluent_bit_running -and $status.coverage) {
        $status.status = if (@($status.coverage.warnings).Count -eq 0) { 'ready' } else { 'degraded' }
    }
    if ($settings.telemetry_profile -eq 'domain') {
        . "$PSScriptRoot\Get-DomainHealth.ps1"
        $status.domain = Get-DomainHealth
        $status.role = $settings.role
        $os = Get-CimInstance Win32_OperatingSystem
        $disk = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='C:'"
        $status.resources = @{free_memory_kb=$os.FreePhysicalMemory;total_memory_kb=$os.TotalVisibleMemorySize;disk_free_bytes=$disk.FreeSpace;disk_size_bytes=$disk.Size}
        $status.fluent_bit_metrics = Invoke-RestMethod -Uri 'http://127.0.0.1:2020/api/v1/metrics' -TimeoutSec 5
        $status.complete = Test-Path "$root\domain-complete.json"
        $status.channel_health = @{}
        foreach ($channel in @($status.coverage.enabled_channels)) {
            try { $status.channel_health[$channel] = (Get-WinEvent -ListLog $channel -ErrorAction Stop).IsEnabled }
            catch { $status.channel_health[$channel] = $false }
        }
        $status.audit_policy = Get-LabAuditPolicy -Root $root
        $status.audit_policy_ok = $status.audit_policy.all_enabled
        if (-not $status.complete -or -not $status.domain.ready -or -not $status.audit_policy_ok -or @($status.channel_health.Values | Where-Object { -not $_ }).Count) { $status.status = 'configuring' }
        # Generate small, genuine Application/PowerShell events to measure delivery lag.
        Write-EventLog -LogName Application -Source RangeLab -EventId 1001 -EntryType Information -Message "TerraLabs delivery heartbeat: $($settings.lab_id) $env:COMPUTERNAME"
    }
} catch {
    $status.status = 'failed'
    $status.health_errors = @($_.Exception.Message)
    $status.error = $_.Exception.Message
}
# Preserve the setup failure even if another health probe fails afterwards.
if ($BootstrapError) {
    $status.status = 'failed'
    $status.bootstrap_error = $BootstrapError
    $status.error = $BootstrapError
}
$json = $status | ConvertTo-Json -Depth 8 -Compress
[IO.File]::WriteAllText("$root\status.json", $json, [Text.UTF8Encoding]::new($false))
# A small health stream travels through Fluent Bit as well as the separate bootstrap report.
if ((Test-Path "$root\health.ndjson") -and (Get-Item "$root\health.ndjson").Length -gt 5MB) { Move-Item "$root\health.ndjson" "$root\health.ndjson.1" -Force }
[IO.File]::AppendAllText("$root\health.ndjson", $json + "`n", [Text.UTF8Encoding]::new($false))
$statusKey = if ($settings.status_key) { $settings.status_key } else { 'windows' }
& $aws s3 cp "$root\status.json" "s3://$($settings.bucket)/status/$statusKey.json" --only-show-errors
if ($LASTEXITCODE -ne 0) { throw 'Cannot publish endpoint readiness report' }
