# Telemetry profile and evidence boundaries

The collection pipeline is:

```text
Windows Event Log / Defender / Sysmon
  -> Fluent Bit winevtlog (full event XML, durable bookmark DB)
  -> filesystem buffer (1 GB limit)
  -> authenticated, certificate-verified HTTPS on private port 5044
  -> Logstash persistent queue
  -> XML parsing and selected ECS mappings
  -> Elasticsearch daily indices + retention policy
  -> Kibana Discover
```

The Windows `winevtlog` XML field is named `System`, but the selected Fluent Bit implementation renders the complete event XML. Parsing the named `EventData` elements avoids language-dependent message text or positional string-insert assumptions. `event.original` preserves that XML; `winlog.event_data` retains named event data as a flattened field. Malformed or unsupported records remain visible with diagnostic tags.

## Enabled auditing

- Every available advanced audit subcategory: success and failure.
- Security process command lines.
- Windows PowerShell script-block, invocation and module logging.
- Local PowerShell transcripts in `C:\ProgramData\RangeLab\Transcripts`. Transcripts are **not currently forwarded**; their corresponding Windows event channels are forwarded.
- Windows Firewall enabled, allowed/blocked traffic logging enabled. Firewall text logs are **not currently forwarded**; relevant event channels and Security filtering-platform audit events are forwarded.
- Required channels: Security, System, Application, Sysmon Operational, Defender Operational and Windows PowerShell Operational.
- Optional operational/security channels include Task Scheduler, WMI, WinRM, RDP, BITS, Code Integrity, AppLocker, Firewall, CAPI2, SMB, NTLM, LSA, DNS, Device Guard and mitigation events. The exact list is in `channels.json`. Missing optional channels are reported instead of silently claimed as covered.

For file/registry Object Access events, SACLs are added to explicit locations: the lab's Audited directory, Public user directory, scheduled-task directory, lab audit registry key and machine Run key. A failure to apply a SACL produces a coverage warning and a degraded readiness status. Other objects require their own SACLs. Domain-controller events do not occur on a standalone endpoint. Enabling an AppLocker channel does not create an AppLocker policy or cause events for actions that no policy audits.

The Sysmon configuration intentionally enables high-volume categories including image loads and process access. File deletion is observed without Sysmon's deleted-file archival feature. Blocking rules are not added. Defender is kept active, so it may prevent attack simulations; prevention is part of the evidence to investigate. There are no antivirus exclusions or tamper-protection bypasses.

## Readiness

Windows publishes a fresh report every minute with Defender status, Sysmon/Fluent Bit service state and the channel/SACL coverage report. A compact health event also passes through Fluent Bit into Elasticsearch.

The collector reports whether it has observed Security, Sysmon and Defender events for the lab, and requires a recent health event through the ingestion pipeline. The UI additionally requires fresh S3 reports from both machines. An idle Defender channel is not required to generate an event every minute.

Starting with lab configuration 0.4.5, collector readiness also verifies that both baseline Kibana dashboards exist. Their titles, paths and availability are included in the collector report; the UI displays available dashboard links in Connection details.

The bootstrap emits a benign Application marker, starts a benign command process and requests a Defender custom scan. These provide genuine events on a deployed endpoint. The repository's local integration test uses **synthetic fixtures**, not these live events.

## Default investigation dashboards

Collector bootstrap automatically provisions **Windows security** and **Common attack behaviors** using the shared definitions in `labs/common/collector/dashboards/`. Dashboard IDs and lab filters are generated from the deployment's lab ID. Both use the existing Windows telemetry data view, a rolling 24-hour range, one-minute refresh, endpoint/log-source controls, timelines and event investigation tables. No cloud-specific dashboard code is required.

The behavior view covers discovery, encoded PowerShell, certutil download/prevention, Run-key changes, tasks, services, account/administrator changes, failed logons, archive creation and EICAR-related paths. These broad behavior searches can match legitimate activity. They are not production detections or claims that ten simulations have executed. New deployments may have zero matching events. For precise exercise validation, create a separate run-specific view using its markers and time range.

Bootstrap creates missing dashboards and verifies them by readback. Repeated startup preserves existing dashboard and data-view edits. Deleting a baseline dashboard makes the new collector report configuring until it is restored; running `python3 configure-kibana.py` from `/opt/range/collector` recreates missing baselines without replacing existing ones. Definitions are delivered through the lab's existing Terraform-managed S3 bootstrap assets.

Existing deployments retain their immutable configuration snapshots. Updating the catalog supplies the baselines to new deployments; it does not silently rewrite old snapshots, redeploy existing machines or replay historical attacks.

## Reliability and capacity

Fluent Bit bookmarks and disk buffers survive service restarts. Logstash uses a persistent queue and a bounded dead-letter queue. Replayed XML events use a deterministic document ID based on lab, host, channel, record ID, timestamp and original XML.

Buffer capacity is finite: extended outages, full disks or Windows log rollover can still lose events. The 1 GB shipper limit and 1 GB Logstash queue are starting values, not guarantees. Review Fluent Bit storage metrics, disk usage, parser-failure tags and Logstash dead-letter entries when running noisy simulations. Fluent Bit's own diagnostic log and Windows transcripts also need periodic retention management for long-lived deployments.

The single-node ELK profile is sized for the first lab. A large domain lab will need measured ingestion rates, larger storage, queue sizing, and potentially distributed Elasticsearch/Logstash. It should reuse the ingestion contract and event mappings, not inherit a claim that one VM can handle every future lab.

## Controlled simulation exercises

The optional [ten-scenario Windows exercise](../simulations/windows-common-10/README.md) provides a manual simulation script with explicit lab and instance identity checks. It exercises discovery, encoded PowerShell, a loopback-only download, Run-key changes, task creation/execution, service installation, a disposable local account, wrong-password attempts, synthetic archive creation and the harmless EICAR antivirus test.

Run-specific queries, raw event references, account identifiers, execution reports and dashboard exports remain local and are excluded from Git. Use a unique exercise marker and a precise time window to validate a run. Broad baseline dashboard matches alone do not establish that an exercise executed successfully.

References: [KQL](https://www.elastic.co/docs/reference/query-languages/kql), [Sysmon events](https://learn.microsoft.com/en-us/sysinternals/downloads/sysmon), [Defender events](https://learn.microsoft.com/en-us/defender-endpoint/troubleshoot-microsoft-defender-antivirus), [EICAR test specification](https://www.eicar.org/download-anti-malware-testfile/).
