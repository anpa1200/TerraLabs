#Requires -RunAsAdministrator
<# Run on your licensed Windows 11 source VM BEFORE capturing/importing its AMI.
   Keep FirstBoot.ps1 beside this script. No AWS credentials are baked into the image. #>
$ErrorActionPreference = 'Stop'
if ((Get-CimInstance Win32_OperatingSystem).ProductType -ne 1) { throw 'This image profile requires Windows 11 client.' }
if ([Environment]::OSVersion.Version.Build -lt 22000) { throw 'Windows 11 build 22000 or later is required.' }
if ((Get-CimInstance Win32_ComputerSystem).PartOfDomain) { throw 'Use a standalone workgroup image for this lab.' }
$root = 'C:\ProgramData\RangeLab'
New-Item -ItemType Directory -Force -Path $root | Out-Null
& icacls.exe $root /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Unable to secure bootstrap directory' }
Copy-Item (Join-Path $PSScriptRoot 'FirstBoot.ps1') (Join-Path $root 'FirstBoot.ps1') -Force
$aws = 'C:\Program Files\Amazon\AWSCLIV2\aws.exe'
if (-not (Test-Path $aws)) {
    $msi = Join-Path $env:TEMP 'range-awscli.msi'
    Invoke-WebRequest 'https://awscli.amazonaws.com/AWSCLIV2.msi' -OutFile $msi -UseBasicParsing
    $signature = Get-AuthenticodeSignature $msi
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Amazon') { throw 'AWS CLI signature verification failed.' }
    $install = Start-Process msiexec.exe -ArgumentList @('/i', "`"$msi`"", '/qn', '/norestart') -Wait -PassThru
    if ($install.ExitCode -notin @(0, 3010)) { throw "AWS CLI installation failed: $($install.ExitCode)" }
    Remove-Item $msi
}
$action = New-ScheduledTaskAction -Execute 'PowerShell.exe' -Argument '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File C:\ProgramData\RangeLab\FirstBoot.ps1'
$triggers = @((New-ScheduledTaskTrigger -AtStartup), (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 5)))
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName 'RangeLab-FirstBoot' -Action $action -Trigger $triggers -Settings $settings -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
Write-Host 'Image bootstrap prepared. Capture/import your Windows 11 BYOL AMI with appropriate Nitro/ENA, UEFI and TPM support.'
Write-Host 'The task only runs configuration when EC2 user-data contains schema range-lab/v1.'
