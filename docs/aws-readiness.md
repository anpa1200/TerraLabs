# AWS readiness, quotas and host allocation

TerraLabs runs this flow for the AWS standalone Windows lab:

Before saving a new deployment, choose the AWS connection. The form reads enabled regions using `DescribeRegions`, then available standard zones using `DescribeAvailabilityZones`. Zone labels include the stable zone ID. Disabled/unconfirmed regions, unavailable/constrained zones, Local Zones and Wavelength Zones are excluded. Changing connection or region clears the zone, and late responses cannot restore an earlier selection. Lookup failures show AWS error details and a retry button; the form cannot submit until a returned region and zone are selected. This discovers account-enabled placement, not host capacity or instance support.

The configuration form also checks regional host/vCPU quotas automatically after placement is loaded and when either instance type changes. Its **Dedicated Host & service quotas** panel shows usage, applied limits, required totals, request status and an editable requested total. **Submit quota request to AWS** is an explicit authenticated action using only account connection, region, instance types and the selected quota/total; it creates no deployment, job, plan or host. Form values are preserved. **Refresh quotas** checks progress; saving stays blocked until current applied limits are sufficient. Requests are deduplicated using AWS request history, and the server recomputes limits and demand before submitting. These configuration actions use bounded SDK calls in the web service; Terraform remains in the worker.

1. **Check AWS readiness** verifies the connection's bound account, image/instance/zone compatibility, the exact Windows instance family's regional Dedicated Host quota and the collector's On-Demand vCPU quota. It displays applied limits, estimated usage, additional lab demand, required totals and request history. Missing/denied quota or usage reads are unknown and block provisioning.
2. If a quota is insufficient, enter a **requested total limit** and select **Submit quota request to AWS**. For zero used hosts and one new lab, a total of one host is sufficient for this quota check. This authenticated action queues a separate worker job; it does not plan, allocate or apply. AWS may open a support case. Existing pending requests are reused instead of submitted again.
3. Refresh readiness after AWS responds. `APPROVED` alone does not unblock the lab: the applied quota must cover usage plus the new demand. Denied/closed requests remain visible. Check failures and request failures retain their full recorded diagnostics.
4. **Generate plan** repeats the read checks before Terraform runs. Review the saved resource changes.
5. **Deploy saved plan** repeats quota/compatibility reads and checks the saved-plan digest. In configuration version 0.4.0 and later, Terraform allocates the Dedicated Host before creating any other managed AWS resource. Read-only data lookups and local random values may precede allocation. Host allocation failure therefore prevents the initial collector/network/storage/identity creation.
6. After allocation, Terraform builds the rest of the lab. The UI shows allocation progress, resource IDs recorded in state and a distinct telemetry stage. Use **Check telemetry** to establish endpoint and log-pipeline readiness.
7. On failure, review diagnostics and the timestamped resource snapshot. Generate a fresh plan for the **same deployment** to resume, or **Destroy lab** to remove it. Cleanup operations do not require passing provisioning quotas. [Cleanup verification](cleanup.md) remains mandatory before local state and inputs are purged.

Old deployments keep their original configuration snapshots. They receive the quota checks, but may still create other resources concurrently with host allocation. Create a new deployment to use the revised Terraform ordering. Existing allocated hosts and running collectors in a deployment's state are reused when possible; planned replacements and tainted state require additional headroom conservatively.

## Permissions

Readiness adds these permissions to the existing provisioning/cleanup policy:

```text
servicequotas:ListServiceQuotas
servicequotas:ListRequestedServiceQuotaChangeHistoryByQuota
ec2:DescribeRegions
ec2:DescribeAvailabilityZones
ec2:DescribeHosts
ec2:DescribeInstances
ec2:DescribeInstanceTypes
```

Compatibility checks also use STS identity, EC2 image/zone/offerings reads and SSM public-image parameter reads. Quota history denial is displayed separately; it does not invalidate an otherwise sufficient applied limit, but prevents safe request deduplication and therefore blocks request submission. The optional write action requires:

```text
servicequotas:RequestServiceQuotaIncrease
```

Users without that permission can request an increase through the linked AWS console, then refresh TerraLabs. Host provisioning still needs `ec2:AllocateHosts` and the other lifecycle permissions described in [cleanup permissions](cleanup.md#aws-read-permissions). These lists supplement the deployment policy; they are not a complete IAM policy.

## What passing checks means

This release checks the regional Dedicated Host count for the exact family and the collector's On-Demand vCPU group. Usage is a point-in-time estimate from AWS hosts and instances, not AWS's authoritative quota-utilization metric. It excludes unused Capacity Reservations and does not evaluate every EC2, EBS, networking, IAM or SSM limit. Other workloads can consume headroom after the check.

AWS regional account verification is separate from quota approval. An allocation error saying the account is **being validated** must be resolved through the AWS instructions in that error; a quota request cannot bypass it. Physical host capacity and permission to allocate are established by actual allocation, not these read calls. `InsufficientHostCapacity` or `InsufficientInstanceCapacity` can require retrying later or selecting another supported placement after resolving partial resources.

The resource snapshot is a safe subset of Terraform state, with identifiers and recorded states only. It is not a live inventory or proof of absence. The cleanup verifier performs the live deletion checks. Hosts can remain billable after later-stage failures or when AWS rejects release; preserve state and retry the supported destruction flow.

## References

- [AWS EC2 quotas and instance groups](https://docs.aws.amazon.com/ec2/latest/instancetypes/ec2-instance-quotas.html)
- [RequestServiceQuotaIncrease and DesiredValue](https://docs.aws.amazon.com/servicequotas/2019-06-24/apireference/API_RequestServiceQuotaIncrease.html)
- [Quota request history](https://docs.aws.amazon.com/servicequotas/2019-06-24/apireference/API_ListRequestedServiceQuotaChangeHistoryByQuota.html)
- [AllocateHosts API](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_AllocateHosts.html)

- [DescribeRegions account opt-in status](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeRegions.html)
- [DescribeAvailabilityZones status and zone types](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeAvailabilityZones.html)
