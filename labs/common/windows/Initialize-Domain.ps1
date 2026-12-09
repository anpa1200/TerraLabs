#Requires -RunAsAdministrator
# Retry-safe EC2Launch task. Checkpoints are written only after verified steps.
$ErrorActionPreference = 'Stop'
$root = 'C:\ProgramData\RangeLab'
$aws = 'C:\Program Files\Amazon\AWSCLIV2\aws.exe'
function Set-DomainStage([string]$Name) {
    $script:stage = $Name
    [IO.File]::WriteAllText("$root\setup-stage.txt", $Name)
    @{stage=$Name;started_at=(Get-Date).ToUniversalTime().ToString('o');pid=$PID} | ConvertTo-Json -Compress | Set-Content "$root\setup-stage.json" -Encoding UTF8
}
Set-DomainStage 'read-settings'
try {
    $settings = Get-Content "$root\settings.json" -Raw | ConvertFrom-Json
    if ($settings.schema -ne 'range-lab/v1' -or $settings.telemetry_profile -ne 'domain' -or $settings.role -notin @('domain-controller','domain-member')) { throw 'Invalid domain settings' }
    $os = Get-CimInstance Win32_OperatingSystem
    if ($os.ProductType -notin @(2,3) -or [int]$os.BuildNumber -lt 26100) { throw 'The domain profile requires Windows Server 2025.' }
    # Promotion can replace the NIC's resolver with the DC itself. Repair DNS
    # before any S3/SSM/download call on the first post-promotion boot.
    if ($settings.role -eq 'domain-controller' -and $os.ProductType -eq 2) {
        Set-DomainStage 'restore-dns-forwarding'
        Import-Module DnsServer
        Set-DnsServerForwarder -IPAddress $settings.dns_forwarder -UseRootHint $false
    }
    $env:AWS_DEFAULT_REGION = $settings.region
    $env:AWS_PAGER = ''
    Set-DomainStage 'install-aws-cli'
    if (-not (Test-Path $aws)) {
        $msi = "$root\AWSCLIV2.msi"
        Invoke-WebRequest 'https://awscli.amazonaws.com/AWSCLIV2.msi' -OutFile $msi -UseBasicParsing
        $signature = Get-AuthenticodeSignature $msi
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Amazon') { throw 'AWS CLI signature verification failed' }
        $install = Start-Process msiexec.exe -ArgumentList @('/i', "`"$msi`"", '/qn', '/norestart') -Wait -PassThru
        if ($install.ExitCode -notin @(0,3010)) { throw 'AWS CLI installation failed' }
        Remove-Item $msi
    }
    Set-DomainStage 'download-assets'
    & $aws s3 sync "s3://$($settings.bucket)/assets/windows/" "$root\assets" --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw 'Unable to download Windows assets' }
    . "$root\assets\Domain-Common.ps1"
    if (Test-Path "$root\domain-complete.json") {
        Set-DomainStage 'complete'
        & "$root\assets\Publish-Status.ps1"
        exit 0
    }
    Set-DomainStage 'name-machine'
    if ($env:COMPUTERNAME -ine $settings.hostname) {
        Rename-Computer -NewName $settings.hostname -Force
        Restart-Computer -Force
        exit 0
    }
    $computer = Get-CimInstance Win32_ComputerSystem
    if ($computer.PartOfDomain -and $computer.Domain -ine $settings.domain_name) { throw 'Refusing to modify a machine in another domain' }
    Set-DomainStage 'initial-telemetry'
    if (-not (Test-Path "$root\telemetry-initialized")) {
        & "$root\assets\Bootstrap-Windows.ps1"
        if (-not $?) { throw 'Initial telemetry setup failed' }
        [IO.File]::WriteAllText("$root\telemetry-initialized", $settings.asset_revision)
    }
    if ($settings.role -eq 'domain-controller') {
        Set-DomainStage 'promote-forest'
        if ((Get-CimInstance Win32_OperatingSystem).ProductType -ne 2) {
            $secrets = Read-LabSecret $settings.secret_parameter
            $builtin = Get-LocalUser | Where-Object { $_.SID.Value -match '-500$' }
            $bootstrapPassword = [Security.SecureString]::new()
            foreach ($c in $secrets.bootstrap_password.ToCharArray()) { $bootstrapPassword.AppendChar($c) }
            $bootstrapPassword.MakeReadOnly()
            Set-LocalUser -Name $builtin.Name -Password $bootstrapPassword
            $dsrmPassword = [Security.SecureString]::new()
            foreach ($c in $secrets.dsrm_password.ToCharArray()) { $dsrmPassword.AppendChar($c) }
            $dsrmPassword.MakeReadOnly()
            Set-DomainStage 'install-ad-ds'
            $feature = Install-WindowsFeature AD-Domain-Services -IncludeManagementTools
            if (-not $feature.Success) { throw 'AD DS feature installation failed' }
            Import-Module ADDSDeployment
            Set-DomainStage 'promote-forest'
            Install-ADDSForest -DomainName $settings.domain_name -DomainNetbiosName $settings.domain_netbios_name -InstallDns -SafeModeAdministratorPassword $dsrmPassword -NoRebootOnCompletion -Force
            $secrets = $null
            Restart-Computer -Force
            exit 0
        }
        Set-DomainStage 'configure-domain'
        & "$root\assets\Configure-Domain.ps1"
        if (-not $?) { throw 'Domain configuration failed' }
    } else {
        Set-DomainStage 'wait-for-domain'
        $adapter = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway } | Select-Object -First 1
        if (-not $adapter) { throw 'No primary network adapter found' }
        if (-not $computer.PartOfDomain) {
            # Each invocation is bounded; the scheduled task retries in five minutes.
            for ($attempt=0; $attempt -lt 30; $attempt++) {
                & $aws s3 cp "s3://$($settings.bucket)/status/dc.json" "$root\dc-status.json" --only-show-errors 2>$null
                if ($LASTEXITCODE -eq 0) {
                    $dcStatus = Get-Content "$root\dc-status.json" -Raw | ConvertFrom-Json
                    if ($dcStatus.domain.ready -and $dcStatus.lab_id -eq $settings.lab_id) { break }
                }
                Start-Sleep 10
            }
            if (-not $dcStatus.domain.ready) { throw 'DC is still provisioning; the task will retry' }
            Set-DnsClientServerAddress -InterfaceIndex $adapter.InterfaceIndex -ServerAddresses $settings.dc_ip
            Set-DomainStage 'offline-domain-join'
            Receive-LabOfflineJoin
            Restart-Computer -Force
            exit 0
        }
        Set-DnsClientServerAddress -InterfaceIndex $adapter.InterfaceIndex -ServerAddresses $settings.dc_ip
        Set-DomainStage 'verify-secure-channel'
        if (-not (Test-ComputerSecureChannel -Server "dc01.$($settings.domain_name)")) { throw 'Domain secure channel is not healthy' }
        & w32tm.exe /config /syncfromflags:domhier /update | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Domain time configuration failed' }
        Restart-Service W32Time
        $adminGroup = (Get-LocalGroup -SID 'S-1-5-32-544').Name
        $rdpGroup = (Get-LocalGroup -SID 'S-1-5-32-555').Name
        foreach ($entry in @(@{Group=$adminGroup;Member="$($settings.domain_netbios_name)\TL-Workstation-Admins"},@{Group=$rdpGroup;Member="$($settings.domain_netbios_name)\Domain Users"})) {
            if (-not (Get-LocalGroupMember $entry.Group | Where-Object Name -eq $entry.Member)) { Add-LocalGroupMember -Group $entry.Group -Member $entry.Member }
        }
        @{ready=$true;domain=$settings.domain_name;role=$settings.role;joined=$true;secure_channel=$true} | ConvertTo-Json | Set-Content "$root\domain-status.json" -Encoding UTF8
    }
    Set-DomainStage 'final-telemetry'
    # Capture role-specific channels after AD/DNS exists, preserving event bookmarks.
    & "$root\assets\Bootstrap-Windows.ps1"
    if (-not $?) { throw 'Final telemetry setup failed' }
    [IO.File]::WriteAllText("$root\domain-complete.json", '{"complete":true}')
    Remove-Item "$root\bootstrap-error.txt" -ErrorAction SilentlyContinue
    Set-DomainStage 'complete'
    & "$root\assets\Publish-Status.ps1"
} catch {
    # Deliberately omit raw exception text: provider/cmdlet errors can include secret values.
    $stage = [IO.File]::ReadAllText("$root\setup-stage.txt")
    $location = [IO.Path]::GetFileName($_.InvocationInfo.ScriptName) + ':' + $_.InvocationInfo.ScriptLineNumber
    $detail = if ($_.Exception.Message -match '^Join provisioning failed: [0-9]+$' -or $_.Exception.Message -like 'Native command failed:*') { $_.Exception.Message } else { $_.Exception.GetType().Name }
    $message = "Domain setup failed at '$stage': $detail ($location); the scheduled task retries."
    [IO.File]::WriteAllText("$root\bootstrap-error.txt", $message)
    if (Test-Path "$root\assets\Publish-Status.ps1") { & "$root\assets\Publish-Status.ps1" -BootstrapError $message }
    exit 1
}
