#Requires -RunAsAdministrator
param([string]$SettingsPath = 'C:\ProgramData\RangeLab\settings.json')
$ErrorActionPreference = 'Stop'
$root = 'C:\ProgramData\RangeLab'
$aws = 'C:\Program Files\Amazon\AWSCLIV2\aws.exe'
$settings = Get-Content $SettingsPath -Raw | ConvertFrom-Json
$env:AWS_DEFAULT_REGION = $settings.region
$env:AWS_PAGER = ''
. "$PSScriptRoot\Telemetry-Common.ps1"
$warnings = [System.Collections.Generic.List[string]]::new()
function Invoke-Native([string]$File, [string[]]$Arguments) {
    & $File @Arguments | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Native command failed: $File $($Arguments -join ' ') (exit code $LASTEXITCODE)" }
}
function Set-PolicyValue([string]$Path, [string]$Name, $Value, [string]$Type = 'DWord') {
    if (-not (Test-Path $Path)) { New-Item $Path -Force | Out-Null }
    New-ItemProperty $Path -Name $Name -Value $Value -PropertyType $Type -Force | Out-Null
}
function Get-VerifiedArchive($Package, [string]$Name) {
    $file = Join-Path $root "$Name.zip"
    if (-not (Test-Path $file) -or (Get-FileHash $file -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Package.sha256) {
        Invoke-WebRequest $Package.url -OutFile $file -UseBasicParsing
    }
    if ((Get-FileHash $file -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Package.sha256) { throw "$Name checksum mismatch; update the package lock after reviewing the official release." }
    # The final domain pass must not overwrite a running Sysmon executable.
    # Compare it with the verified archive rather than trusting a marker file.
    if ($Name -eq 'sysmon' -and (Test-Path "$root\sysmon\Sysmon64.exe")) {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $archive = [IO.Compression.ZipFile]::OpenRead($file)
        try {
            $entry = $archive.GetEntry('Sysmon64.exe')
            if (-not $entry) { throw 'Verified Sysmon package has no Sysmon64.exe' }
            $stream = $entry.Open(); $sha = [Security.Cryptography.SHA256]::Create()
            try { $expected = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-','').ToLowerInvariant() }
            finally { $stream.Dispose(); $sha.Dispose() }
            if ((Get-FileHash "$root\sysmon\Sysmon64.exe" -Algorithm SHA256).Hash.ToLowerInvariant() -eq $expected) { return }
        } finally { $archive.Dispose() }
    }
    Expand-Archive $file -DestinationPath (Join-Path $root $Name) -Force
}

New-Item -ItemType Directory -Force "$root\buffer", "$root\Audited", "$root\Transcripts" | Out-Null
if ($settings.telemetry_profile -eq 'domain') {
    # Standard users can create their own transcripts without reading others' files.
    # Parent bootstrap assets and credentials retain the original administrator ACL.
    $transcriptAcl = Get-Acl "$root\Transcripts"
    $authenticated = [Security.Principal.SecurityIdentifier]::new('S-1-5-11')
    $creator = [Security.Principal.SecurityIdentifier]::new('S-1-3-0')
    $transcriptAcl.SetAccessRule([Security.AccessControl.FileSystemAccessRule]::new($authenticated,[Security.AccessControl.FileSystemRights]'CreateFiles,CreateDirectories,ReadAttributes,ReadPermissions,Traverse',[Security.AccessControl.InheritanceFlags]::ContainerInherit,[Security.AccessControl.PropagationFlags]::None,[Security.AccessControl.AccessControlType]::Allow))
    $transcriptAcl.SetAccessRule([Security.AccessControl.FileSystemAccessRule]::new($creator,[Security.AccessControl.FileSystemRights]::Modify,[Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit',[Security.AccessControl.PropagationFlags]::InheritOnly,[Security.AccessControl.AccessControlType]::Allow))
    Set-Acl "$root\Transcripts" $transcriptAcl
}
$os = Get-CimInstance Win32_OperatingSystem
if ($settings.windows_profile -eq 'windows-server-2025') {
    if ($os.ProductType -notin @(2,3) -or [int]$os.BuildNumber -lt 26100) { throw 'The selected profile requires Windows Server 2025.' }
} elseif (-not $settings.windows_profile -or $settings.windows_profile -eq 'windows11-byol') {
    if ($os.ProductType -ne 1 -or [int]$os.BuildNumber -lt 22000) { throw 'The supplied image is not Windows 11 client.' }
} else { throw 'Unsupported Windows profile.' }
if ($settings.telemetry_profile -ne 'domain' -and (Get-CimInstance Win32_ComputerSystem).PartOfDomain) { throw 'The standalone lab requires a workgroup image; domain membership is not changed automatically.' }
$secretJson = & $aws ssm get-parameter --name $settings.secret_parameter --with-decryption --query Parameter.Value --output text
if ($LASTEXITCODE -ne 0) { throw 'Cannot read the endpoint SSM parameter.' }
Add-Type -AssemblyName System.Web.Extensions
$secrets = [System.Web.Script.Serialization.JavaScriptSerializer]::new().DeserializeObject($secretJson)
if ($settings.role -ne 'domain-controller') {
# Avoid passing plaintext secrets as PowerShell cmdlet arguments (module logging captures those).
$password = [Security.SecureString]::new()
foreach ($character in $secrets.admin_password.ToCharArray()) { $password.AppendChar($character) }
$password.MakeReadOnly()
$account = Get-LocalUser -Name $secrets.admin_username -ErrorAction SilentlyContinue
if ($account) { Set-LocalUser -Name $secrets.admin_username -Password $password }
else { New-LocalUser -Name $secrets.admin_username -Password $password -Description 'TerraLabs operator' | Out-Null }
$adminGroup = (Get-LocalGroup -SID 'S-1-5-32-544').Name
if (-not (Get-LocalGroupMember $adminGroup | Where-Object { $_.SID -eq (Get-LocalUser $secrets.admin_username).SID })) {
    Add-LocalGroupMember -Group $adminGroup -Member $secrets.admin_username
}
}
Set-PolicyValue 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server' 'fDenyTSConnections' 0
Set-PolicyValue 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp' 'UserAuthentication' 1
Enable-LabFirewallLogging
if (Get-NetFirewallRule -Name 'RangeLab-RDP' -ErrorAction SilentlyContinue) { Remove-NetFirewallRule -Name 'RangeLab-RDP' }
New-NetFirewallRule -Name 'RangeLab-RDP' -DisplayName 'TerraLabs RDP from operator' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 3389 -RemoteAddress $settings.admin_cidr -Profile Any | Out-Null

# Broad lab audit profile, including success/failure on every available subcategory.
Set-PolicyValue 'HKLM:\SYSTEM\CurrentControlSet\Control\Lsa' 'SCENoApplyLegacyAuditPolicy' 1
# /category:* applies to all subcategories; /subcategory:* is not accepted by
# auditpol /set on supported Windows Server builds (ERROR_INVALID_PARAMETER).
Invoke-Native 'auditpol.exe' @('/set','/category:*','/success:enable','/failure:enable')
Get-LabAuditPolicy -Root $root -SnapshotPath "$root\audit-policy.csv" | Out-Null
Set-PolicyValue 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System\Audit' 'ProcessCreationIncludeCmdLine_Enabled' 1
Set-PolicyValue 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\PowerShell\ScriptBlockLogging' 'EnableScriptBlockLogging' 1
Set-PolicyValue 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\PowerShell\ScriptBlockLogging' 'EnableScriptBlockInvocationLogging' 1
Set-PolicyValue 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\PowerShell\ModuleLogging' 'EnableModuleLogging' 1
Set-PolicyValue 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\PowerShell\ModuleLogging\ModuleNames' '*' '*' 'String'
Set-PolicyValue 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\PowerShell\Transcription' 'EnableTranscripting' 1
Set-PolicyValue 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\PowerShell\Transcription' 'EnableInvocationHeader' 1
Set-PolicyValue 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\PowerShell\Transcription' 'OutputDirectory' "$root\Transcripts" 'String'

# Object-access audit policy also needs SACLs. Apply them to explicit lab/critical paths.
$everyone = [System.Security.Principal.SecurityIdentifier]::new('S-1-1-0')
$auditFlags = [System.Security.AccessControl.AuditFlags]'Success,Failure'
$saclPaths = @("$root\Audited", 'C:\Users\Public', 'C:\Windows\System32\Tasks')
foreach ($path in $saclPaths) {
    try {
        $acl = Get-Acl $path -Audit
        $rule = [System.Security.AccessControl.FileSystemAuditRule]::new($everyone, [System.Security.AccessControl.FileSystemRights]'Write,Delete,ChangePermissions,TakeOwnership', [System.Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit', [System.Security.AccessControl.PropagationFlags]::None, $auditFlags)
        $acl.SetAuditRule($rule)
        Set-Acl $path $acl
    } catch { $warnings.Add("SACL not applied: $path") }
}
New-Item 'HKLM:\SOFTWARE\RangeLab\Audited' -Force | Out-Null
foreach ($path in @('HKLM:\SOFTWARE\RangeLab\Audited','HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run')) {
    try {
        $acl = Get-Acl $path -Audit
        $rule = [System.Security.AccessControl.RegistryAuditRule]::new($everyone, [System.Security.AccessControl.RegistryRights]'SetValue,CreateSubKey,Delete,ChangePermissions,TakeOwnership', [System.Security.AccessControl.InheritanceFlags]::ContainerInherit, [System.Security.AccessControl.PropagationFlags]::None, $auditFlags)
        $acl.SetAuditRule($rule)
        Set-Acl $path $acl
    } catch { $warnings.Add("SACL not applied: $path") }
}

# Keep Defender protection active. Never add simulation exclusions or disable tamper protection.
Set-MpPreference -DisableRealtimeMonitoring $false -DisableBehaviorMonitoring $false -DisableIOAVProtection $false -DisableScriptScanning $false -DisableBlockAtFirstSeen $false -PUAProtection Enabled
Update-MpSignature
$defender = Get-MpComputerStatus
if (-not $defender.AntivirusEnabled -or -not $defender.RealTimeProtectionEnabled) { throw 'Defender is not active. Resolve image/tamper-policy settings before retrying.' }

$packages = Get-Content "$PSScriptRoot\packages.json" -Raw | ConvertFrom-Json
Get-VerifiedArchive $packages.sysmon 'sysmon'
$sysmon = "$root\sysmon\Sysmon64.exe"
$signature = Get-AuthenticodeSignature $sysmon
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Microsoft') { throw 'Sysmon Authenticode verification failed.' }
$sysmonConfig = if ($settings.telemetry_profile -eq 'domain') { "$PSScriptRoot\sysmon-domain.xml" } else { "$PSScriptRoot\sysmon.xml" }
if (Get-Service -Name Sysmon64,Sysmon -ErrorAction SilentlyContinue) { Invoke-Native $sysmon @('-accepteula','-c',$sysmonConfig) }
else { Invoke-Native $sysmon @('-accepteula','-i',$sysmonConfig) }

$profile = Get-Content "$PSScriptRoot\channels.json" -Raw | ConvertFrom-Json
if ($settings.role -eq 'domain-controller' -and $os.ProductType -eq 2) {
    $domainChannels = Get-Content "$PSScriptRoot\channels-domain.json" -Raw | ConvertFrom-Json
    $profile.required = @($profile.required) + @($domainChannels.required)
    $profile.optional = @($profile.optional) + @($domainChannels.optional)
}
$logs = @(Get-WinEvent -ListLog * -ErrorAction SilentlyContinue)
$available = @($logs | Select-Object -ExpandProperty LogName)
$classicLogs = @($logs | Where-Object IsClassicLog | Select-Object -ExpandProperty LogName)
$enabled = [System.Collections.Generic.List[string]]::new()
$missing = [System.Collections.Generic.List[string]]::new()
$retainedLogLimits = @{}
foreach ($channel in @($profile.required) + @($profile.optional)) {
    if ($available -contains $channel) {
        if ($channel -in $classicLogs -or $channel -in @('Security','System','Application','Windows PowerShell','Directory Service','DNS Server','DFS Replication','Active Directory Web Services')) {
            if ($channel -eq 'Active Directory Web Services') {
                # Server 2025 protects this classic log's configuration, including
                # from SYSTEM. Keep its vendor ACL/size; verify it can be collected.
                $log = $logs | Where-Object LogName -eq $channel | Select-Object -First 1
                if (-not $log.IsEnabled) { throw "Required AD Web Services log is disabled" }
                if ($log.RecordCount -gt 0) { Get-WinEvent -LogName $channel -MaxEvents 1 -ErrorAction Stop | Out-Null }
                $retainedLogLimits[$channel] = $log.MaximumSizeInBytes
            } else { Invoke-Native 'wevtutil.exe' @('sl', $channel, '/ms:134217728') }
        } else {
            Invoke-Native 'wevtutil.exe' @('sl', $channel, '/e:true', '/ms:134217728')
        }
        $enabled.Add($channel)
    } elseif ($profile.required -contains $channel) { throw "Required event channel missing: $channel" }
    else { $missing.Add($channel) }
}
Invoke-Native 'wevtutil.exe' @('sl','Security','/ms:1073741824')
Invoke-Native 'wevtutil.exe' @('sl','Microsoft-Windows-Sysmon/Operational','/ms:536870912')
@{enabled_channels=@($enabled); unavailable_optional_channels=@($missing); retained_vendor_log_limits=$retainedLogLimits; warnings=@($warnings); sacl_paths=$saclPaths; audit_profile='all-subcategories-success-failure'} | ConvertTo-Json -Depth 5 | Set-Content "$root\coverage.json" -Encoding UTF8

# The collector publishes a public CA only. Its private key never leaves the logging VM.
for ($i=0; $i -lt 180; $i++) {
    & $aws s3 cp "s3://$($settings.bucket)/public/ca.crt" "$root\ca.crt" --only-show-errors 2>$null
    if ($LASTEXITCODE -eq 0) { break }
    Start-Sleep 10
}
if (-not (Test-Path "$root\ca.crt")) { throw 'Collector certificate is not available yet.' }
$fluentService = Get-Service fluent-bit -ErrorAction SilentlyContinue
if ($fluentService) { Stop-Service fluent-bit -Force }
Get-VerifiedArchive $packages.fluent_bit 'fluent-bit'
$fluent = (Get-ChildItem "$root\fluent-bit" -Filter fluent-bit.exe -Recurse | Select-Object -First 1).FullName
if (-not $fluent) { throw 'Fluent Bit executable missing from package' }
$template = if ($settings.telemetry_profile -eq 'domain') { 'fluent-bit-domain.conf.template' } else { 'fluent-bit.conf.template' }
$content = Get-Content "$PSScriptRoot\$template" -Raw
$content = $content.Replace('@@CHANNELS@@', ($enabled -join ',')).Replace('@@LAB_ID@@', $settings.lab_id).Replace('@@COLLECTOR_IP@@', $settings.collector_ip).Replace('@@INGEST_PASSWORD@@', $secrets.ingest_password)
$content = $content.Replace('@@OPERATIONAL_CHANNELS@@', (($enabled | Where-Object { $_ -notin @('Security','Microsoft-Windows-Sysmon/Operational') }) -join ',')).Replace('@@HOSTNAME@@', $env:COMPUTERNAME).Replace('@@ROLE@@', [string]$settings.role)
[IO.File]::WriteAllText("$root\fluent-bit.conf", $content, [Text.UTF8Encoding]::new($false))
[IO.File]::WriteAllText("$root\parsers.conf", "[PARSER]`n    Name json`n    Format json`n", [Text.UTF8Encoding]::new($false))
Invoke-Native $fluent @('--dry-run','-c',"$root\fluent-bit.conf")
$binPath = "`"$fluent`" -c `"$root\fluent-bit.conf`""
if ($fluentService) {
    $service = Get-CimInstance Win32_Service -Filter "Name='fluent-bit'"
    $changed = Invoke-CimMethod -InputObject $service -MethodName Change -Arguments @{PathName=$binPath;StartMode='Automatic'}
    if ($changed.ReturnValue -ne 0) { throw "Fluent Bit service update failed: $($changed.ReturnValue)" }
}
else { New-Service -Name fluent-bit -BinaryPathName $binPath -StartupType Automatic -Description 'TerraLabs buffered event forwarding' | Out-Null }
Invoke-Native 'sc.exe' @('failure','fluent-bit','reset= 86400','actions= restart/5000/restart/10000/restart/30000')
Start-Service fluent-bit

# Readiness is published periodically, including after reboots. It is distinct from Terraform apply.
$action = New-ScheduledTaskAction -Execute 'PowerShell.exe' -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File $root\assets\Publish-Status.ps1"
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName 'RangeLab-Health' -Action $action -Trigger $trigger -User 'SYSTEM' -RunLevel Highest -Settings (New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable) -Force | Out-Null
if (-not [Diagnostics.EventLog]::SourceExists('RangeLab')) { New-EventLog -LogName Application -Source RangeLab }
Write-EventLog -LogName Application -Source RangeLab -EventId 1000 -EntryType Information -Message "TerraLabs telemetry smoke marker: $($settings.lab_id)"
Start-Process "$env:WINDIR\System32\cmd.exe" -ArgumentList '/c echo RangeLab-Sysmon-Smoke' -Wait -WindowStyle Hidden
# A benign scan produces genuine Defender operational events; no malware is executed.
Start-MpScan -ScanType CustomScan -ScanPath "$root\Audited"
Remove-Item "$root\bootstrap-error.txt" -ErrorAction SilentlyContinue
& "$PSScriptRoot\Publish-Status.ps1"
$secrets = $null; $secretJson = $null; $content = $null; $password = $null
