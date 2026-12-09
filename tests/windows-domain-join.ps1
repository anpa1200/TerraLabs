$ErrorActionPreference='Stop'
. "$PSScriptRoot/../labs/common/windows/Domain-Common.ps1"
$root=Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory $root | Out-Null
$settings=@{join_parameter='/fixture/join';lab_id='fixture';bucket='fixture-private'}
$fixture=Join-Path $root 'native-join.fixture'
[IO.File]::WriteAllBytes($fixture,[Text.Encoding]::Unicode.GetBytes(('Fixture native UTF16 join bytes. '*600)))
$script:manifest=@{schema='terralabs/offline-join-v1';lab_id='fixture';bucket='fixture-private';key='private/offline-join/WIN01.txt';sha256=(Get-FileHash $fixture -Algorithm SHA256).Hash.ToLowerInvariant();size=(Get-Item $fixture).Length}
$script:joinCalls=0
function Read-LabSecret { $script:manifest }
function Test-Aws { Copy-Item $fixture $args[3] -Force; $global:LASTEXITCODE=0 }
function djoin.exe {
    if ((Get-FileHash $args[2] -Algorithm SHA256).Hash -ne (Get-FileHash $fixture -Algorithm SHA256).Hash) { throw 'Native join bytes changed' }
    $script:joinCalls++
    $global:LASTEXITCODE=0
}
$aws='Test-Aws'
try {
    if ($manifest.size -le 8192 -or ($manifest | ConvertTo-Json -Compress).Length -gt 1024) { throw 'Fixture must exceed SSM limits while its reference remains small' }
    Receive-LabOfflineJoin
    if ($script:joinCalls -ne 1 -or (Test-Path (Join-Path $root 'join.txt'))) { throw 'Successful join must clean its local package' }
    $manifest.sha256='0'*64
    $rejected=$false
    try { Receive-LabOfflineJoin } catch { $rejected=$_.Exception.Message -eq 'Offline join integrity verification failed' }
    if (-not $rejected -or $script:joinCalls -ne 1 -or (Test-Path (Join-Path $root 'join.txt'))) { throw 'Modified join bytes were not rejected and cleaned' }
    $manifest.bucket='another-lab'
    $rejected=$false
    try { Receive-LabOfflineJoin } catch { $rejected=$_.Exception.Message -eq 'Invalid offline join reference' }
    if (-not $rejected) { throw 'A reference to another lab must be rejected' }
    'Large native join transport, integrity and ownership checks passed'
} finally { Remove-Item $root -Force -Recurse }
