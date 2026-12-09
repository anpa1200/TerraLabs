# Invoked from the minute health task; configuration markers alone cannot prove readiness.
function Get-DomainHealth {
    $computer = Get-CimInstance Win32_ComputerSystem
    $result = @{ready=$false;role=$settings.role;domain=$computer.Domain;joined=$computer.PartOfDomain}
    if (-not $computer.PartOfDomain -or $computer.Domain -ine $settings.domain_name) { return $result }
    if ($settings.role -eq 'domain-controller') {
        Import-Module ActiveDirectory
        $domain = Get-ADDomain
        $base = "OU=TerraLabs,$($domain.DistinguishedName)"
        $counts = @{}
        $expected = @{Regular=30;Privileged=10;Administrators=3;ForestAdministrators=1}
        foreach ($name in $expected.Keys) { $counts[$name] = @(Get-ADUser -Filter 'Enabled -eq $true' -SearchBase "OU=$name,$base" -SearchScope OneLevel).Count }
        $result.counts = $counts
        $result.account_counts_match = @($expected.Keys | Where-Object { $counts[$_] -ne $expected[$_] }).Count -eq 0
        $result.privilege_memberships = @{}
        $expectedGroups = @{512=@('admin01','admin02','admin03','god-admin');518=@('god-admin');519=@('god-admin')}
        foreach ($rid in $expectedGroups.Keys) {
            $members = @(Get-ADGroupMember -Identity "$($domain.DomainSID.Value)-$rid" | Where-Object { $_.SID.Value -ne "$($domain.DomainSID.Value)-500" } | Select-Object -ExpandProperty SamAccountName)
            $result.privilege_memberships[[string]$rid] = -not (Compare-Object ($expectedGroups[$rid] | Sort-Object) ($members | Sort-Object))
        }
        $operators = @(Get-ADGroupMember TL-Workstation-Admins | Select-Object -ExpandProperty SamAccountName)
        $expectedOperators = @(1..10 | ForEach-Object { 'priv{0:D2}' -f $_ })
        $result.privilege_memberships.operators = -not (Compare-Object ($expectedOperators | Sort-Object) ($operators | Sort-Object))
        $result.builtin_administrator_disabled = -not (Get-ADUser -Identity "$($domain.DomainSID.Value)-500").Enabled
        $result.services = @{}
        foreach ($name in @('NTDS','DNS','Kdc','Netlogon','DFSR','ADWS','W32Time')) { $result.services[$name] = (Get-Service $name).Status -eq 'Running' }
        $shares = @(Get-SmbShare | Select-Object -ExpandProperty Name)
        $result.sysvol = 'SYSVOL' -in $shares
        $result.netlogon = 'NETLOGON' -in $shares
        $result.dns_srv = [bool](Resolve-DnsName "_ldap._tcp.dc._msdcs.$($settings.domain_name)" -Type SRV -Server $settings.dc_ip)
        $acl = Get-Acl "AD:\$($domain.DistinguishedName)" -Audit
        $result.directory_sacl = @($acl.Audit | Where-Object { $_.ActiveDirectoryRights -band [DirectoryServices.ActiveDirectoryRights]::WriteProperty }).Count -gt 0
        $result.join_published = Test-Path "$root\join-published"
        $result.ready = $result.account_counts_match -and $result.builtin_administrator_disabled -and (@($result.privilege_memberships.Values | Where-Object { -not $_ }).Count -eq 0) -and (@($result.services.Values | Where-Object { -not $_ }).Count -eq 0) -and $result.sysvol -and $result.netlogon -and $result.dns_srv -and $result.directory_sacl -and $result.join_published
    } else {
        $result.secure_channel = Test-ComputerSecureChannel -Server "dc01.$($settings.domain_name)"
        $result.ready = $result.secure_channel
    }
    return $result
}
