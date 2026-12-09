#Requires -RunAsAdministrator
$ErrorActionPreference = 'Stop'
$root = 'C:\ProgramData\RangeLab'
function Set-ConfigurationStage([string]$Name) {
    [IO.File]::WriteAllText("$root\setup-stage.txt", $Name)
    @{stage=$Name;started_at=(Get-Date).ToUniversalTime().ToString('o');pid=$PID} | ConvertTo-Json -Compress | Set-Content "$root\setup-stage.json" -Encoding UTF8
}
$aws = 'C:\Program Files\Amazon\AWSCLIV2\aws.exe'
$settings = Get-Content "$root\settings.json" -Raw | ConvertFrom-Json
Set-ConfigurationStage 'configure-domain-dns'
. "$PSScriptRoot\Domain-Common.ps1"
Import-Module ActiveDirectory
Import-Module DnsServer
$domain = Get-ADDomain -Identity $settings.domain_name
$dn = $domain.DistinguishedName
if ($domain.NetBIOSName -ne $settings.domain_netbios_name) { throw 'Domain identity mismatch' }
$adapter = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway } | Select-Object -First 1
Set-DnsClientServerAddress -InterfaceIndex $adapter.InterfaceIndex -ServerAddresses $settings.dc_ip
Set-DnsServerForwarder -IPAddress $settings.dns_forwarder -UseRootHint $false
# The single DC is the forest time source; members follow domain hierarchy.
& w32tm.exe /config /manualpeerlist:169.254.169.123,0x8 /syncfromflags:manual /reliable:yes /update | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'DC time configuration failed' }
Restart-Service W32Time
Set-ADDefaultDomainPasswordPolicy -Identity $dn -ComplexityEnabled $true -MinPasswordLength 16 -PasswordHistoryCount 24 -LockoutThreshold 10 -LockoutDuration (New-TimeSpan -Minutes 15) -LockoutObservationWindow (New-TimeSpan -Minutes 15) -MaxPasswordAge (New-TimeSpan -Days 90) -MinPasswordAge (New-TimeSpan -Days 1) -ReversibleEncryptionEnabled $false
$base = "OU=TerraLabs,$dn"
Set-ConfigurationStage 'configure-directory-structure'
if (-not (Get-ADOrganizationalUnit -Filter "DistinguishedName -eq '$base'")) { New-ADOrganizationalUnit -Name TerraLabs -Path $dn -ProtectedFromAccidentalDeletion $true | Out-Null }
$ous = @{regular='Regular';privileged='Privileged';admins='Administrators';forest_admin='ForestAdministrators'}
foreach ($name in @($ous.Values)+@('Workstations','Groups')) {
    if (-not (Get-ADOrganizationalUnit -Filter "DistinguishedName -eq 'OU=$name,$base'")) { New-ADOrganizationalUnit -Name $name -Path $base -ProtectedFromAccidentalDeletion $true | Out-Null }
}
$groupName = 'TL-Workstation-Admins'
if (-not (Get-ADGroup -Filter "SamAccountName -eq '$groupName'")) { New-ADGroup -Name $groupName -SamAccountName $groupName -GroupScope Global -GroupCategory Security -Path "OU=Groups,$base" | Out-Null }

# Directory change/access events require SACLs as well as advanced audit policy.
$everyone = [Security.Principal.SecurityIdentifier]::new('S-1-1-0')
$flags = [Security.AccessControl.AuditFlags]'Success,Failure'
$writeRights = [DirectoryServices.ActiveDirectoryRights]'CreateChild,DeleteChild,WriteProperty,Delete,WriteDacl,WriteOwner'
function Set-DirectoryAudit([string]$Path) {
    $acl = Get-Acl "AD:\$Path" -Audit
    $rule = [DirectoryServices.ActiveDirectoryAuditRule]::new($everyone,$writeRights,$flags,[DirectoryServices.ActiveDirectorySecurityInheritance]::All)
    $acl.SetAuditRule($rule)
    Set-Acl -Path "AD:\$Path" -AclObject $acl
}
foreach ($path in @($dn,$base,"CN=Users,$dn","CN=Computers,$dn","OU=Domain Controllers,$dn","CN=Policies,CN=System,$dn","CN=AdminSDHolder,CN=System,$dn")) { Set-DirectoryAudit $path }
$rootDse = Get-ADRootDSE
foreach ($path in @($rootDse.configurationNamingContext,$rootDse.schemaNamingContext)) { Set-DirectoryAudit $path }
# Observe replication extended-right use without granting replication permissions.
$acl = Get-Acl "AD:\$dn" -Audit
foreach ($right in @('1131f6aa-9c07-11d1-f79f-00c04fc2dcd2','1131f6ad-9c07-11d1-f79f-00c04fc2dcd2','89e95b76-444d-4c62-991a-0facbeda640c')) {
    $acl.AddAuditRule([DirectoryServices.ActiveDirectoryAuditRule]::new($everyone,[DirectoryServices.ActiveDirectoryRights]::ExtendedRight,$flags,[Guid]$right,[DirectoryServices.ActiveDirectorySecurityInheritance]::None))
}
Set-Acl "AD:\$dn" $acl

$domainAdmins = Get-ADGroup -Identity "$($domain.DomainSID.Value)-512"
$enterpriseAdmins = Get-ADGroup -Identity "$($domain.DomainSID.Value)-519"
$schemaAdmins = Get-ADGroup -Identity "$($domain.DomainSID.Value)-518"
$counts = @{}
Set-ConfigurationStage 'configure-tiered-users'
foreach ($tier in @('regular','privileged','admins','forest_admin')) {
    $accounts = @(Read-LabSecret $settings.account_parameters.$tier)
    foreach ($account in $accounts) {
        $username = $account.username
        if (-not (Get-ADUser -Filter "SamAccountName -eq '$username'")) {
            $accountPassword = [Security.SecureString]::new()
            foreach ($c in $account.password.ToCharArray()) { $accountPassword.AppendChar($c) }
            $accountPassword.MakeReadOnly()
            New-ADUser -Name $username -SamAccountName $username -UserPrincipalName "$username@$($settings.domain_name)" -Path "OU=$($ous[$tier]),$base" -AccountPassword $accountPassword -Enabled $true -ChangePasswordAtLogon $false -Description "TerraLabs $tier" | Out-Null
        }
        $groups = switch ($tier) {
            'privileged' { @($groupName) }
            'admins' { @($domainAdmins) }
            'forest_admin' { @($domainAdmins,$enterpriseAdmins,$schemaAdmins) }
            default { @() }
        }
        foreach ($group in $groups) { Add-ADGroupMember -Identity $group -Members $username }
        if ($tier -in @('admins','forest_admin')) { Set-DirectoryAudit (Get-ADUser $username).DistinguishedName }
    }
    $counts[$tier] = @(Get-ADUser -Filter * -SearchBase "OU=$($ous[$tier]),$base" -SearchScope OneLevel).Count
    if ($counts[$tier] -ne $accounts.Count) { throw "Unexpected user count for $tier" }
    $accounts = $null
}
foreach ($group in @($domainAdmins,$enterpriseAdmins,$schemaAdmins,(Get-ADGroup $groupName))) { Set-DirectoryAudit $group.DistinguishedName }
# Helpdesk delegation applies ONLY to Regular OU user objects, never privileged OUs.
Set-ConfigurationStage 'configure-helpdesk-delegation'
$regularPath = "AD:\OU=Regular,$base"
$acl = Get-Acl $regularPath
$delegate = (Get-ADGroup $groupName).SID
$userClass = [Guid]'bf967aba-0de6-11d0-a285-00aa003049e2'
$rules = @(
    @{Right='ExtendedRight';Id='00299570-246d-11d0-a768-00aa006e0529'},
    @{Right='WriteProperty';Id='28630ebf-41d5-11d1-a9c1-0000f80367c1'},
    @{Right='WriteProperty';Id='bf967a0a-0de6-11d0-a285-00aa003049e2'}
)
foreach ($item in $rules) {
    $acl.AddAccessRule([DirectoryServices.ActiveDirectoryAccessRule]::new($delegate,[DirectoryServices.ActiveDirectoryRights]$item.Right,[Security.AccessControl.AccessControlType]::Allow,[Guid]$item.Id,[DirectoryServices.ActiveDirectorySecurityInheritance]::Descendents,$userClass))
}
Set-Acl $regularPath $acl

Set-ConfigurationStage 'configure-dns-logging'
# Despite its name, MaxMBFileSize is expressed in bytes on the DNS provider.
Set-DnsServerDiagnostics -EnableLoggingToFile $true -LogFilePath "$env:WINDIR\System32\dns\terralabs-dns.log" -MaxMBFileSize 100MB -EnableLogFileRollover $true -WriteThrough $true -Queries $true -QuestionTransactions $true -Answers $true -ReceivePackets $true -SendPackets $true -TcpPackets $true -UdpPackets $true -FullPackets $true -Updates $true -Notifications $true
Set-ConfigurationStage 'configure-sysvol-auditing'
foreach ($path in @("$env:WINDIR\SYSVOL\domain")) {
    $acl = Get-Acl $path -Audit
    $acl.SetAuditRule([Security.AccessControl.FileSystemAuditRule]::new($everyone,[Security.AccessControl.FileSystemRights]'Write,Delete,ChangePermissions,TakeOwnership',[Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit',[Security.AccessControl.PropagationFlags]::None,$flags))
    Set-Acl $path $acl
}
# Provision once: repeating /reuse after the member joins could reset its trust password.
if (-not (Test-Path "$root\join-published")) {
    Set-ConfigurationStage 'provision-offline-join'
    try {
        & djoin.exe /provision /domain $settings.domain_name /machine WIN01 /machineou "OU=Workstations,$base" /savefile "$root\join.txt" /reuse | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Join provisioning failed: $LASTEXITCODE" }
        $joinKey = 'private/offline-join/WIN01.txt'
        & $aws s3api put-object --bucket $settings.bucket --key $joinKey --body "$root\join.txt" --server-side-encryption AES256 --output json | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Failed uploading the encrypted offline join object' }
        # Keep the native UTF-16 bytes in private S3; large join blobs exceed SSM's limit.
        Add-Type -AssemblyName System.Web.Extensions
        $serializer = [System.Web.Script.Serialization.JavaScriptSerializer]::new()
        $manifest = @{schema='terralabs/offline-join-v1';lab_id=$settings.lab_id;bucket=$settings.bucket;key=$joinKey;sha256=(Get-FileHash "$root\join.txt" -Algorithm SHA256).Hash.ToLowerInvariant();size=(Get-Item "$root\join.txt").Length}
        $body = @{Name=$settings.join_parameter;Type='SecureString';Tier='Advanced';Overwrite=$true;Value=$serializer.Serialize($manifest)}
        [IO.File]::WriteAllText("$root\join-request.json", $serializer.Serialize($body))
        Set-ConfigurationStage 'publish-offline-join'
        & $aws ssm put-parameter --cli-input-json "file://$root\join-request.json" --output json | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Failed publishing offline join parameter' }
        [IO.File]::WriteAllText("$root\join-published", 'true')
    } finally { Remove-Item "$root\join.txt","$root\join-request.json" -Force -ErrorAction SilentlyContinue; $body=$null }
}
# Built-in Administrator stays disabled; the 44 lab users are the enabled human accounts.
Set-ConfigurationStage 'verify-domain-services'
Disable-ADAccount -Identity "$($domain.DomainSID.Value)-500"
$shares = @(Get-SmbShare | Select-Object -ExpandProperty Name)
if ('SYSVOL' -notin $shares -or 'NETLOGON' -notin $shares) { throw 'SYSVOL/NETLOGON are not ready yet' }
$null = Resolve-DnsName "_ldap._tcp.dc._msdcs.$($settings.domain_name)" -Type SRV -Server $settings.dc_ip
@{ready=$true;domain=$settings.domain_name;role=$settings.role;counts=$counts;directory_sacl=$true;join_published=$true;sysvol=$true;netlogon=$true} | ConvertTo-Json -Depth 5 | Set-Content "$root\domain-status.json" -Encoding UTF8
