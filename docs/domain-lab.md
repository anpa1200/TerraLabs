# Active Directory lab

The `windows-domain-aws` configuration creates **DC01 + WIN01 + one ELK collector** in an isolated AWS VPC. Both Windows machines use official Amazon-owned **Windows Server 2025 Full Base** AMIs, with standard On-Demand tenancy. This profile does not allocate a Dedicated Host. Windows 11 BYOL remains available in the separate standalone configuration.

Open **Active Directory · DC + endpoint** in the catalog to read the interactive architecture guide, select an account/region/zone, and review a generated Terraform plan. Adding the configuration does not deploy it.

```mermaid
flowchart LR
  OP[Operator public IPv4 /32] -->|RDP 3389| DC[DC01: AD DS + DNS]
  OP -->|RDP 3389| WIN[WIN01: domain member]
  OP -->|HTTPS 443| K[Kibana]
  WIN -->|Private AD / DNS / Kerberos / RPC| DC
  DC -->|Fluent Bit: TLS 5044| LS[Logstash]
  WIN -->|Fluent Bit: TLS 5044| LS
  LS --> ES[Elasticsearch]
  ES --> K
  DC -->|Write join reference + checksum| SSM[SSM SecureString]
  SSM -->|Read protected reference| WIN
  DC -->|Write encrypted join object| S3
  S3 -->|Download and verify join bytes| WIN
  DC -->|Own status| S3[Private S3 artifacts + status]
  WIN -->|Own status| S3
```

## Accounts and privileges

Exactly **44 enabled human domain users** are provisioned with separate generated 32-character passwords. Each tier has its own OU and encrypted SSM parameter.

| Accounts | Count | Privileges |
|---|---:|---|
| `user01`–`user30` | 30 | Domain Users; RDP to WIN01; no local administration |
| `priv01`–`priv10` | 10 | `TL-Workstation-Admins`: WIN01 local administration plus reset/unlock/password-change-required delegation over the **Regular OU only** |
| `admin01`–`admin03` | 3 | Domain Admins |
| `god-admin` | 1 | Domain Admins + Enterprise Admins + Schema Admins |

The default logon prefix is `TERRALABS`, for example `TERRALABS\user01`. The default DNS domain is `terralabs.test`; this first profile restricts custom names to `.test`. AD built-in and computer accounts are additional technical objects. The built-in domain Administrator is disabled once the lab administrators exist. A separate local recovery administrator remains on WIN01.

The generated passwords are not published as Terraform outputs or embedded in user data. Outputs contain `domain_credentials_parameters`, `dc_recovery_credentials_parameter`, `windows_credentials_parameter` and `collector_credentials_parameter`. Retrieve the required parameter using the AWS console or an authorized AWS CLI session with decryption. Do not paste passwords into logged command lines. Terraform state and saved plans contain sensitive values and remain private in the worker volume.

The endpoint does not receive a domain administrator password. DC01 publishes the native machine-specific offline join file to an encrypted, private S3 object. Its Advanced SecureString parameter contains a small reference with the deployment identity, exact object key, size and SHA-256. This handles native join files larger than SSM's 8 KiB value limit. WIN01 verifies the reference and downloaded bytes, joins, deletes its temporary file and reboots. IAM grants the DC write access and WIN01 read access to that exact object; the collector cannot read it. Both cloud artifacts are deployment-owned and removed on destroy. The DC runtime parameter write is excluded from Terraform value drift.

## Setup and readiness

1. Choose a connection, enabled region and an available zone that offers **all three** VM types. Default demand is **12 Standard On-Demand vCPUs**: DC 2 + endpoint 2 + ELK 8. Physical capacity is not reserved by a read check.
2. Supply the domain identity, operator IPv4 `/32`, local recovery password and capacities. Review the saved plan before apply.
3. The retryable guest tasks rename each Windows machine. Both install Defender configuration, Sysmon, auditing and Fluent Bit before domain changes.
4. DC01 installs AD DS/DNS, creates the forest, reboots, installs directory SACLs, creates accounts/delegations and provisions the offline join blob.
5. WIN01 waits for the DC, uses its private address for DNS, applies the join blob and reboots. Its secure channel must pass before setup completes.
6. **Check telemetry** reads separate DC, endpoint and collector reports. It requires matching host/deployment identity, fresh status, active services, DC account counts/services/SYSVOL/NETLOGON/SRV records, member trust, per-host event and file ingestion, and no recent parsing errors.

Guest setup checkpoints and reports are under `C:\ProgramData\RangeLab`, restricted to SYSTEM and administrators. `RangeLab-DomainSetup` retries every five minutes and at startup. `RangeLab-Health` reports every minute. A failed stage is reported without copying secret-bearing provider output into the UI.

All three VMs have minimal SSM management transport permissions for diagnosis. Parameter access remains restricted to each role. Setup reports include the current stage, start time and safe native-command error details; audit checks use disposable backup filenames so repeated health checks do not fail on existing files.

The existing AWS lab was repaired and validated on 2026-12-09: domain identity, 44 users, tier authentication, scoped delegation, member trust, DNS/SYSVOL, protection and live telemetry. See the [validation record](validation.md). This does not yet prove a clean deployment with every fix or every possible detection scenario.

## Telemetry contract

| Source | DC01 | WIN01 | Elasticsearch evidence |
|---|---|---|---|
| Advanced auditing: all available success/failure subcategories | Yes | Yes | `windows.security`, original XML, `winlog.event_data` |
| Defender Antivirus operational events | Yes | Yes | `windows.defender` |
| Broad Sysmon process/network/file/registry/WMI/DNS/tampering events | Yes | Yes | `windows.sysmon` |
| PowerShell module/script-block/invocation events | Yes | Yes | `windows.operational`, 4103/4104 |
| PowerShell transcript files | Yes | Yes | `windows.powershell_transcript` raw lines |
| Shared Windows operational channel profile | Yes | Yes | `winlog.channel`; absent optional channels explicitly reported |
| Directory Service, DNS Server/Audit, DFS Replication | Yes | — | `windows.directory_service`, `windows.dns_server`, `windows.dfs_replication` |
| DNS query/response debug file | Yes | — | `windows.dns_debug` raw lines |
| Allowed/dropped Windows Firewall log | Yes | Yes | `windows.firewall` raw lines |
| Directory and SYSVOL SACL events | Yes | — | 4662, 4663, 5136/5137/5139/5141 and share events |
| Service/audit/coverage/resource/Fluent Bit counters | Yes | Yes | `range.health` plus separate S3 reports |

Directory SACLs cover writes, object creation/deletion and permissions on the domain, configuration/schema roots, lab OUs, Users/Computers, Domain Controllers OU, GPO container, AdminSDHolder and explicit protected users/groups. Domain-root replication extended rights receive audit entries; no replication permissions are granted by this setup. Read visibility still depends on the configured SACL: enabling an audit subcategory alone does not generate every object-access event. See [Microsoft's directory changes policy](https://learn.microsoft.com/en-us/windows/security/threat-protection/auditing/audit-directory-service-changes) and [4662 prerequisites](https://learn.microsoft.com/en-us/defender-for-identity/deploy/configure-windows-event-collection).

Fluent Bit uses separate threaded Security, Sysmon and operational inputs, polling every 250 ms with a 1 MiB read limit per cycle. Persistent bookmarks and filesystem buffers survive retries. TLS certificate/hostname verification and authenticated HTTP JSON protect delivery to Logstash. The queue is bounded at 4 GiB. The domain collector uses four processing workers on its default eight-vCPU instance; standalone keeps two. The domain Sysmon profile excludes only Fluent Bit buffer/bookmark file IO; process and other Sysmon coverage remains enabled.

Security event storage is 1 GiB per machine; Sysmon is 512 MiB. Other channels use 128 MiB, except the protected classic AD Web Services log: its vendor size/ACL are retained and reported, while read access is verified. Firewall logging grants its service write access only to the firewall log directory. DNS debug logs use the supported `C:\Windows\System32\dns\terralabs-dns*.log` location, 100 MiB per rollover file and write-through logging. Fluent Bit also collects the previous lab location during repair. Windows wildcard paths use backslashes, including nested transcript directories.

These sizes, queues and disk capacity are finite. DNS rollover files and transcripts accumulate locally; monitor disk use and archive evidence before cleanup. High-volume auditing can exceed available throughput or retention. Health reports include Fluent Bit counters and disk/memory information; dashboards expose `event.ingestion_delay_seconds`. Readiness checks actual per-host Security/Sysmon freshness, file-source evidence and recent normalization failures.

`@timestamp` is the Windows event creation time or health source time. Raw file-log timestamps use Fluent Bit collection time. `event.ingested` is set by Logstash. XML `UserData` is preserved in `winlog.user_data`; source XML stays in `event.original`. Unnamed `EventData` values are retained as `param1`, `param2`, etc.; empty data is valid. File records remain raw individual lines, not parsed packet or multi-line transcript objects.

Coverage is broad but not universal: no packet capture, every ETW provider, MDE/XDR sensor, Entra audit ingestion, AD CS, trusts or second DC. AppLocker/WDAC channel collection does not imply enforcement. Defender remains active without simulation exclusions.

## Dashboards and detection testing

Each deployment creates four scoped dashboards without overwriting analyst customizations on retry:

- **Windows security** — existing endpoint overview.
- **Common attack behaviors** — existing investigation searches.
- **Active Directory** — authentication, privileged logons, user/group lifecycle, directory changes, DNS and SYSVOL.
- **Domain telemetry health** — per-host health, source distribution, ingestion lag and raw file logs.

The [domain query catalog](../labs/windows-domain/detection-queries.json) includes ten investigation searches. Add `lab.id.keyword: "<deployment lab_id>"`, select a precise time window, and filter by `host.name: DC01` or `WIN01`. Ticket requests, failed logons and 4662 events require context; they are not attack verdicts.

Start with normal domain logons, a harmless test-user description change followed by restoration, and a benign Defender scan. Verify actor, source host, object DN, event code, time and original XML. Record the expected evidence and cleanup for each later scenario. Provisioning account events are setup evidence, not attacks. Initial provisioning evidence can age out under retention; quiet channels may need fresh benign activity before a later readiness check.

## Cost and cleanup

This lab uses three On-Demand VMs, Windows Server license-included images, three encrypted root volumes, one ELK data volume, public IPv4 addresses, S3 and SSM parameters. The advanced join parameter and other services may incur charges. It does not need Dedicated Host quota or allocation. Verify current pricing in the selected region before apply.

Use the existing **Destroy lab** flow and inspect the saved destroy plan. Cleanup inventories every module instance, domain credential parameter, join parameter, disk, role, bucket and network resource by deployment ownership. Source AWS AMIs and their backing snapshots are retained. Cloud cleanup is only successful after independent AWS verification; local secrets/state remain available for recovery if deletion fails. Saved non-secret configuration supports redeployment with fresh random domain passwords.

## References

- [AD domain/trust firewall ports](https://learn.microsoft.com/en-us/troubleshoot/windows-server/identity/config-firewall-for-ad-domains-and-trusts)
- [Offline domain join](https://learn.microsoft.com/en-us/windows-server/remote/remote-access/directaccess/directaccess-offline-domain-join)
- [DNS debug logging options](https://learn.microsoft.com/en-us/powershell/module/dnsserver/set-dnsserverdiagnostics?view=windowsserver2025-ps)
- [Fluent Bit Windows Event Log input](https://docs.fluentbit.io/manual/data-pipeline/inputs/windows-event-log-winevtlog)
