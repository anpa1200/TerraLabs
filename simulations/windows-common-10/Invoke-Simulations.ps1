#Requires -RunAsAdministrator
# Controlled telemetry exercises: no exploitation, credential theft, real malware,
# destructive payloads, external targets, or security-control disabling.
param(
    [Parameter(Mandatory)][ValidatePattern('^TLAB[0-9]{8}T[0-9]{4}Z$')][string]$RunId,
    [Parameter(Mandatory)][string]$ExpectedLabId,
    [Parameter(Mandatory)][string]$ExpectedInstanceId
)
$ErrorActionPreference = 'Stop'
$settings = Get-Content 'C:\ProgramData\RangeLab\settings.json' -Raw | ConvertFrom-Json
if ($settings.lab_id -ne $ExpectedLabId) { throw 'Lab identity mismatch' }
$token = Invoke-RestMethod -Method Put -Uri 'http://169.254.169.254/latest/api/token' -Headers @{'X-aws-ec2-metadata-token-ttl-seconds'='60'} -TimeoutSec 5
$instance = Invoke-RestMethod -Uri 'http://169.254.169.254/latest/meta-data/instance-id' -Headers @{'X-aws-ec2-metadata-token'=$token} -TimeoutSec 5
if ($instance -ne $ExpectedInstanceId) { throw 'Instance identity mismatch' }
$defender = Get-MpComputerStatus
if (-not ($defender.AntivirusEnabled -and $defender.RealTimeProtectionEnabled)) { throw 'Defender must remain active' }
foreach ($service in @('Sysmon64','fluent-bit')) {
    if ((Get-Service $service).Status -ne 'Running') { throw "Required telemetry service is not running: $service" }
}
$root = "C:\ProgramData\RangeLab\Audited\$RunId"
$taskName = "TerraLabs-$RunId-S05"
$serviceName = "TL-$RunId-S06"
$runValue = "TerraLabs-$RunId-S04"
$runKey = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run'
$testUser = 'tl' + $RunId.Substring(4,8) + $RunId.Substring(13,4)
if (Test-Path $root) { throw 'This run directory already exists; use a new run ID' }
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) { throw 'Task name collision' }
if (Get-Service $serviceName -ErrorAction SilentlyContinue) { throw 'Service name collision' }
if (Get-LocalUser $testUser -ErrorAction SilentlyContinue) { throw 'User name collision' }
if ((Get-Item $runKey).GetValueNames() -contains $runValue) { throw 'Run value name collision' }
New-Item -ItemType Directory -Path $root | Out-Null
$report = [ordered]@{run_id=$RunId; lab_id=$ExpectedLabId; instance_id=$instance; host=$env:COMPUTERNAME; started_at=(Get-Date).ToUniversalTime().ToString('o'); scenarios=@(); cleanup=@{}}
$adminGroup = (Get-LocalGroup -SID 'S-1-5-32-544').Name
$script:accountCreated = $false
$script:userSid = $null

function Native([string]$File, [string[]]$Arguments) {
    & $File @Arguments | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "$File returned exit code $LASTEXITCODE" }
}
function Scenario([string]$Id, [string]$Name, [scriptblock]$Body) {
    $item = [ordered]@{id=$Id;name=$Name;started_at=(Get-Date).ToUniversalTime().ToString('o');status='running'}
    try { $item.evidence = & $Body; $item.status='completed' }
    catch { $item.status='failed'; $item.error=$_.Exception.Message }
    $item.finished_at=(Get-Date).ToUniversalTime().ToString('o')
    $report.scenarios += $item
    Write-Output ($item | ConvertTo-Json -Depth 8 -Compress)
}
function New-TestPassword {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $secure = [Security.SecureString]::new()
    foreach ($ch in ('Aa1!' + [Convert]::ToBase64String($bytes)).ToCharArray()) { $secure.AppendChar($ch) }
    $secure.MakeReadOnly()
    return $secure
}
try {
    Scenario 'S01' 'System, user and network discovery' {
        $output = "$root\$RunId-S01-discovery.txt"
        Native 'cmd.exe' @('/d','/c',"(whoami /all & hostname & ipconfig /all) > `"$output`" & rem $RunId-S01")
        if ((Get-Item $output).Length -eq 0) { throw 'Discovery output was empty' }
        @{output_created=$true; commands=@('whoami /all','hostname','ipconfig /all')}
    }
    Scenario 'S02' 'Encoded PowerShell execution' {
        $output = "$root\$RunId-S02.txt"
        $payload = "[IO.File]::WriteAllText('$output','Harmless encoded execution marker $RunId-S02')"
        $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($payload))
        Native 'cmd.exe' @('/d','/c',"powershell.exe -NoProfile -NonInteractive -EncodedCommand $encoded & rem $RunId-S02")
        if (-not (Test-Path $output)) { throw 'Encoded command marker was not created' }
        @{marker_created=$true; payload='Write a text marker only'}
    }
    Scenario 'S03' 'Certutil file download from loopback' {
        $ready = "$root\S03-port.txt"
        $job = Start-Job -ArgumentList $ready,"Harmless download marker $RunId-S03" -ScriptBlock {
            param($ReadyFile,$Body)
            $listener=[Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,0)
            $listener.Start()
            [IO.File]::WriteAllText($ReadyFile,[string]$listener.LocalEndpoint.Port)
            $deadline=(Get-Date).AddSeconds(45)
            try {
                while ((Get-Date) -lt $deadline) {
                    if (-not $listener.Pending()) { Start-Sleep -Milliseconds 100; continue }
                    $client=$listener.AcceptTcpClient()
                    try {
                        $stream=$client.GetStream();$stream.ReadTimeout=5000
                        $reader=[IO.StreamReader]::new($stream)
                        while ($reader.ReadLine()) { }
                        $bytes=[Text.Encoding]::ASCII.GetBytes($Body)
                        $header=[Text.Encoding]::ASCII.GetBytes("HTTP/1.1 200 OK`r`nContent-Type: text/plain`r`nContent-Length: $($bytes.Length)`r`nConnection: close`r`n`r`n")
                        $stream.Write($header,0,$header.Length);$stream.Write($bytes,0,$bytes.Length);$stream.Flush()
                    } finally { $client.Close() }
                }
            } finally { $listener.Stop() }
        }
        $url=$null
        try {
            for ($n=0;$n -lt 100 -and -not (Test-Path $ready);$n++) { Start-Sleep -Milliseconds 100 }
            if (-not (Test-Path $ready)) { throw 'Loopback test server did not start' }
            $port=[int](Get-Content $ready -Raw)
            $url="http://127.0.0.1:$port/$RunId-S03.txt"
            $destination="$root\$RunId-S03-downloaded.txt"
            Native 'certutil.exe' @('-urlcache','-split','-f',$url,$destination)
            if ((Get-Content $destination -Raw) -ne "Harmless download marker $RunId-S03") { throw 'Downloaded marker mismatch' }
            @{download_verified=$true;source='127.0.0.1 only';port=$port}
        } finally {
            Stop-Job $job -ErrorAction SilentlyContinue;Remove-Job $job -Force -ErrorAction SilentlyContinue
            if ($url) { & certutil.exe -urlcache $url delete | Out-Null }
        }
    }
    Scenario 'S04' 'Registry Run-key persistence' {
        try {
            $value="cmd.exe /d /c echo $RunId-S04 > `"$root\run-marker.txt`""
            New-ItemProperty -Path $runKey -Name $runValue -Value $value -PropertyType String | Out-Null
            if ((Get-ItemPropertyValue $runKey $runValue) -ne $value) { throw 'Run value readback mismatch' }
            @{run_value=$runValue;created_and_read_back=$true;logon_execution_tested=$false}
        } finally { Remove-ItemProperty $runKey $runValue -ErrorAction SilentlyContinue }
    }
    Scenario 'S05' 'Scheduled task persistence and execution' {
        try {
            $output="$root\$RunId-S05.txt"
            $action=New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/d /c echo $RunId-S05 > `"$output`""
            $trigger=New-ScheduledTaskTrigger -Once -At (Get-Date).AddHours(1)
            Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -User 'SYSTEM' -RunLevel Highest | Out-Null
            Start-ScheduledTask -TaskName $taskName
            for ($n=0;$n -lt 30 -and -not (Test-Path $output);$n++) { Start-Sleep -Milliseconds 500 }
            if (-not (Test-Path $output)) { throw 'Task was created but its marker was not observed' }
            @{task=$taskName;execution_marker_created=$true}
        } finally {
            if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
                Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
                Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
            }
        }
    }
    Scenario 'S06' 'Windows service installation' {
        try {
            # Test installation telemetry only. This harmless command is never started.
            $binary="C:\Windows\System32\cmd.exe /d /c echo $RunId-S06"
            Native 'sc.exe' @('create',$serviceName,'binPath=',$binary,'start=','demand','DisplayName=',"TerraLabs $RunId-S06")
            if (-not (Get-Service $serviceName -ErrorAction SilentlyContinue)) { throw 'Service creation was not observed' }
            @{service=$serviceName;installed=$true;started=$false}
        } finally { if (Get-Service $serviceName -ErrorAction SilentlyContinue) { Native 'sc.exe' @('delete',$serviceName) } }
    }
    Scenario 'S07' 'Local account creation and administrator-group addition' {
        New-LocalUser -Name $testUser -Password (New-TestPassword) -Disabled -Description "Temporary TerraLabs test $RunId-S07" | Out-Null
        $script:accountCreated=$true
        $script:userSid=(Get-LocalUser $testUser).SID.Value
        try {
            Add-LocalGroupMember -Group $adminGroup -Member $testUser
            if (-not (Get-LocalGroupMember $adminGroup | Where-Object {$_.SID.Value -eq $script:userSid})) { throw 'Group membership not observed' }
            @{username=$testUser;sid=$script:userSid;admin_membership_verified=$true;account_disabled_during_membership=$true}
        } finally { Remove-LocalGroupMember -Group $adminGroup -Member $testUser -ErrorAction SilentlyContinue }
    }
    Scenario 'S08' 'Three failed password attempts against the disposable account' {
        if (-not $script:accountCreated) { throw 'Disposable account prerequisite failed' }
        if (Get-LocalGroupMember $adminGroup | Where-Object {$_.SID.Value -eq $script:userSid}) { throw 'Test account must not have administrator membership' }
        Enable-LocalUser $testUser
        Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class TerraLabsLogon {
 [DllImport("advapi32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
 public static extern bool LogonUser(string u,string d,string p,int type,int provider,out IntPtr token);
 [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr h);
}
'@
        try {
            $codes=@()
            for ($n=1;$n -le 3;$n++) {
                $handle=[IntPtr]::Zero
                $ok=[TerraLabsLogon]::LogonUser($testUser,'.',"IntentionallyWrong-$RunId-$n",3,0,[ref]$handle)
                $code=[Runtime.InteropServices.Marshal]::GetLastWin32Error()
                if ($handle -ne [IntPtr]::Zero) { [void][TerraLabsLogon]::CloseHandle($handle) }
                if ($ok) { throw 'Unexpected successful test authentication' }
                $codes+=$code
                Start-Sleep -Milliseconds 500
            }
            @{username=$testUser;attempts=3;win32_errors=$codes;real_accounts_targeted=$false}
        } finally { Disable-LocalUser $testUser }
    }
    Scenario 'S09' 'Collection staging and archive creation' {
        $source=New-Item -ItemType Directory -Path "$root\$RunId-S09-synthetic"
        foreach ($n in 1..3) { [IO.File]::WriteAllText((Join-Path $source.FullName "sample-$n.txt"),"Synthetic training data only: $RunId-S09 item $n") }
        $archive="$root\$RunId-S09.zip"
        Native 'powershell.exe' @('-NoProfile','-NonInteractive','-Command',"Compress-Archive -LiteralPath '$($source.FullName)' -DestinationPath '$archive'")
        if (-not (Test-Path $archive)) { throw 'Archive was not created' }
        @{archive_created=$true;synthetic_files=3;real_user_data_accessed=$false;exfiltration=$false}
    }
    Scenario 'S10' 'EICAR antivirus detection test' {
        $start=Get-Date
        $file="$root\$RunId-S10-eicar.com.txt"
        # Standard harmless AV test string; it is never executed.
        $sample='X5O!P%@AP[4\PZX54(P^)7CC)7}' + '$EICAR-STANDARD-' + 'ANTIVIRUS-TEST-FILE!$H+H*'
        $writeBlocked=$false
        try { [IO.File]::WriteAllText($file,$sample,[Text.Encoding]::ASCII) }
        catch { $writeBlocked=$true }
        $detections=@()
        for ($n=0;$n -lt 24;$n++) {
            $detections=@(Get-WinEvent -FilterHashtable @{LogName='Microsoft-Windows-Windows Defender/Operational';Id=1116;StartTime=$start} -ErrorAction SilentlyContinue | Where-Object {$_.ToXml().Contains($RunId)})
            if ($detections.Count) { break }
            Start-Sleep -Seconds 2
        }
        if (-not $detections.Count) { throw 'No matching Defender detection was observed within 48 seconds' }
        @{defender_detection_observed=$true;event_record_ids=@($detections.RecordId);write_blocked=$writeBlocked;test_file_executed=$false}
    }
} finally {
    $errors=[System.Collections.Generic.List[string]]::new()
    try { if ((Get-Item $runKey).GetValueNames() -contains $runValue) { Remove-ItemProperty $runKey $runValue } } catch { $errors.Add('Run value cleanup: '+$_.Exception.Message) }
    try { if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) { Stop-ScheduledTask $taskName;Unregister-ScheduledTask $taskName -Confirm:$false } } catch { $errors.Add('Task cleanup: '+$_.Exception.Message) }
    try { if (Get-Service $serviceName -ErrorAction SilentlyContinue) { Native 'sc.exe' @('delete',$serviceName) } } catch { $errors.Add('Service cleanup: '+$_.Exception.Message) }
    try { if ($script:accountCreated -and (Get-LocalUser $testUser -ErrorAction SilentlyContinue)) { Remove-LocalUser $testUser } } catch { $errors.Add('User cleanup: '+$_.Exception.Message) }
    try { if (Test-Path $root) { Remove-Item -LiteralPath $root -Recurse -Force } } catch { $errors.Add('Test files cleanup: '+$_.Exception.Message) }
    $report.cleanup=@{
        run_value_absent=(-not ((Get-Item $runKey).GetValueNames() -contains $runValue))
        task_absent=(-not [bool](Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue))
        service_absent=(-not [bool](Get-Service $serviceName -ErrorAction SilentlyContinue))
        user_absent=(-not [bool](Get-LocalUser $testUser -ErrorAction SilentlyContinue))
        test_directory_absent=(-not (Test-Path $root))
        errors=@($errors)
        logs_and_defender_detection_history_retained=$true
    }
    $report.finished_at=(Get-Date).ToUniversalTime().ToString('o')
    $reportDirectory='C:\ProgramData\RangeLab\SimulationReports'
    New-Item -ItemType Directory -Force $reportDirectory | Out-Null
    $json=$report | ConvertTo-Json -Depth 12
    [IO.File]::WriteAllText("$reportDirectory\$RunId.json",$json,[Text.UTF8Encoding]::new($false))
    Write-Output 'TERRALABS_FINAL_REPORT'
    Write-Output ($report | ConvertTo-Json -Depth 12 -Compress)
}
if (@($report.scenarios | Where-Object status -ne 'completed').Count -or $errors.Count) { exit 1 }
