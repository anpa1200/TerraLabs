$ErrorActionPreference = 'Stop'
$root = 'C:\ProgramData\RangeLab'
$aws = 'C:\Program Files\Amazon\AWSCLIV2\aws.exe'
try {
    $token = Invoke-RestMethod -Method Put -Uri 'http://169.254.169.254/latest/api/token' -Headers @{'X-aws-ec2-metadata-token-ttl-seconds'='21600'} -TimeoutSec 5
    $headers = @{'X-aws-ec2-metadata-token'=$token}
    $settings = Invoke-RestMethod -Uri 'http://169.254.169.254/latest/user-data' -Headers $headers -TimeoutSec 5
    if ($settings -is [string]) { $settings = $settings | ConvertFrom-Json }
    if ($settings.schema -ne 'range-lab/v1') { exit 0 }
    $instance = Invoke-RestMethod -Uri 'http://169.254.169.254/latest/meta-data/instance-id' -Headers $headers -TimeoutSec 5
    $marker = Join-Path $root 'configured.json'
    if (Test-Path $marker) {
        $previous = Get-Content $marker -Raw | ConvertFrom-Json
        if ($previous.instance -eq $instance -and $previous.revision -eq $settings.asset_revision) { exit 0 }
    }
    $settings | ConvertTo-Json | Set-Content (Join-Path $root 'settings.json') -Encoding UTF8
    $env:AWS_DEFAULT_REGION = $settings.region
    $env:AWS_PAGER = ''
    & $aws s3 sync "s3://$($settings.bucket)/assets/windows/" "$root\assets" --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw 'Unable to download lab configuration. Check the instance role and outbound HTTPS.' }
    & "$root\assets\Bootstrap-Windows.ps1" -SettingsPath "$root\settings.json"
    if (-not $?) { throw 'Windows initialization failed' }
    @{instance=$instance; revision=$settings.asset_revision; completed=(Get-Date).ToUniversalTime().ToString('o')} | ConvertTo-Json | Set-Content $marker -Encoding UTF8
} catch {
    $_.Exception.Message | Set-Content "$root\bootstrap-error.txt"
    if (Test-Path "$root\assets\Publish-Status.ps1") { & "$root\assets\Publish-Status.ps1" -BootstrapError $_.Exception.Message }
    exit 1
}
