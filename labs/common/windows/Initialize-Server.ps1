#Requires -RunAsAdministrator
# EC2Launch installs this retryable task on the official AWS Server 2025 image.
$ErrorActionPreference = 'Stop'
$root = 'C:\ProgramData\RangeLab'
$aws = 'C:\Program Files\Amazon\AWSCLIV2\aws.exe'
try {
    $settings = Get-Content "$root\settings.json" -Raw | ConvertFrom-Json
    if ($settings.schema -ne 'range-lab/v1' -or $settings.windows_profile -ne 'windows-server-2025') { throw 'Invalid Server lab settings' }
    $os = Get-CimInstance Win32_OperatingSystem
    if ($os.ProductType -ne 3 -or [int]$os.BuildNumber -lt 26100) { throw 'This profile requires standalone Windows Server 2025.' }
    if ((Get-CimInstance Win32_ComputerSystem).PartOfDomain) { throw 'Use a workgroup image for the standalone lab.' }
    $token = Invoke-RestMethod -Method Put -Uri 'http://169.254.169.254/latest/api/token' -Headers @{'X-aws-ec2-metadata-token-ttl-seconds'='21600'} -TimeoutSec 5
    $instance = Invoke-RestMethod -Uri 'http://169.254.169.254/latest/meta-data/instance-id' -Headers @{'X-aws-ec2-metadata-token'=$token} -TimeoutSec 5
    $marker = "$root\configured.json"
    if (Test-Path $marker) {
        $previous = Get-Content $marker -Raw | ConvertFrom-Json
        if ($previous.instance -eq $instance -and $previous.revision -eq $settings.asset_revision) { exit 0 }
    }
    if (-not (Test-Path $aws)) {
        $msi = Join-Path $root 'AWSCLIV2.msi'
        Invoke-WebRequest 'https://awscli.amazonaws.com/AWSCLIV2.msi' -OutFile $msi -UseBasicParsing
        $signature = Get-AuthenticodeSignature $msi
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Amazon') { throw 'AWS CLI signature verification failed.' }
        $install = Start-Process msiexec.exe -ArgumentList @('/i', "`"$msi`"", '/qn', '/norestart') -Wait -PassThru
        if ($install.ExitCode -notin @(0,3010) -or -not (Test-Path $aws)) { throw 'AWS CLI installation failed.' }
        Remove-Item $msi
    }
    $env:AWS_DEFAULT_REGION = $settings.region
    $env:AWS_PAGER = ''
    & $aws s3 sync "s3://$($settings.bucket)/assets/windows/" "$root\assets" --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw 'Unable to download lab assets. Check the instance role and outbound HTTPS.' }
    & "$root\assets\Bootstrap-Windows.ps1" -SettingsPath "$root\settings.json"
    if (-not $?) { throw 'Windows initialization failed' }
    @{instance=$instance; revision=$settings.asset_revision; completed=(Get-Date).ToUniversalTime().ToString('o')} | ConvertTo-Json | Set-Content $marker -Encoding UTF8
} catch {
    $_.Exception.Message | Set-Content "$root\bootstrap-error.txt"
    if (Test-Path "$root\assets\Publish-Status.ps1") { & "$root\assets\Publish-Status.ps1" -BootstrapError $_.Exception.Message }
    exit 1
}
