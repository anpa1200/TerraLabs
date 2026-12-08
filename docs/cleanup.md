# Destroy a lab and verify cleanup

## A lab that never reached apply

A failed plan can leave local work files without creating AWS resources or Terraform state. A zero-resource destroy plan does not establish cloud cleanup, and **Verify cleanup** is not applicable. Use **Discard undeployed lab** instead. The worker checks that no apply/destroy was requested, no cloud resources were recorded, and no state or backup exists before removing local deployment files and stored inputs. A state file, prior apply or recorded resource blocks local discard and requires the normal destruction/recovery workflow. The result says **Undeployed lab discarded**, with cloud verification marked `not_applicable`; resources created outside TerraLabs are not checked.

## A lab with a recorded deployment

Open the deployment, then use **Destroy lab**. This generates a saved Terraform destroy plan and captures an inventory before any resource is deleted. Review the resource changes, retained resources and any inventory gaps. Export investigation evidence you want to keep.

Select **Destroy lab & verify cleanup** to apply that exact saved plan. TerraLabs checks its digest and uses Terraform's state locking and stale-plan protection. The worker captures the inventory again immediately before applying it. Failed discovery checks block deletion so the worker can still identify attached data before the VMs disappear.

Deletion and verification run in the worker even if you close your browser. **Cleanup verified for the recorded scope** appears only after the AWS checks pass, Terraform state contains no managed resources, and local deployment artifacts are removed. **Verify cleanup** reruns verification; **Download cleanup report** exports JSON evidence. Reverification reads AWS resources and can finish a pending local purge. Terraform remains the only cloud deletion engine.

Failed runs show the recorded error and recovery guidance above the action buttons. **Download full debug report** exports all recorded events, timestamps and configuration identity. New runs retain Terraform diagnostic locations, process exit/timing details and exception traces without local variables. AWS cleanup errors include the message, operation and response/request metadata when available. Secrets, raw state/plans and diagnostic expression values are excluded. Earlier logs cannot recover details that were not originally recorded.

## What is checked

| Scope | Evidence required |
|---|---|
| Account and region | Fresh STS identity matches the inventory's bound account; session region matches |
| Terraform | No managed resources in the post-destroy state, including nested modules |
| Windows and collector VMs | Recorded EC2 instance IDs are absent or terminated; shutting-down is insufficient |
| Deployment-owned Dedicated Host | Terraform terminates Windows before releasing the host; its recorded ID must be absent or in `released` / `released-permanent-failure` state. An available, pending, under-assessment or failed-but-unreleased host prevents verified cleanup |
| Disks | Recorded root and attached EBS volumes, plus discovered volumes, are absent |
| Network | Recorded/discovered interfaces, security groups, subnets, route tables, internet gateway, VPC and any tagged EIPs are absent |
| Artifacts | Lab bucket absent from the authenticated account's paginated bucket inventory |
| Credentials | Lab SSM parameter names, IAM roles and instance profiles are absent; parent deletion covers inline policies |
| Snapshots and images | Lab-tagged snapshots/images, snapshots of known lab disks and backing snapshots of discovered lab images are absent; known snapshot/image IDs are also checked in EC2 Recycle Bin |
| Discovery | Lab-tag sweeps, exact resource IDs, network interfaces in known lab VPCs, S3/IAM name prefixes and the SSM namespace; Recycle Bin snapshots linked to lab disks and images linked by known ID or namespace-prefixed name |
| Local artifacts | This deployment's worker directory is removed, including state backups, saved plans, working files and catalog snapshot; encrypted input values, outputs, readiness and saved-plan metadata are cleared from the database |

The inventory stores identifiers and ownership scope, not full Terraform state or secret values. It survives local workspace removal so you can repeat AWS checks later. The report includes timestamps, account/region, per-resource results, discovery failures, Terraform evidence, local cleanup status and explicit limitations.

An empty Terraform state alone is insufficient. Access denial, throttling, connectivity failures and unsupported resource types produce **unknown**, never a successful deletion claim. AWS resource propagation is retried up to three verification rounds, with five seconds between rounds when resources remain. Long-running deletion can require a later **Verify cleanup**.

## Dedicated Host release

A lab-owned `aws_ec2_host` is deleted through the saved Terraform destroy plan, which releases the physical host after dependent instances terminate. The UI explicitly shows how many host resources the reviewed plan will release, the termination/release progress and the final AWS evidence. Terraform reporting deletion complete is an intermediate event; `DescribeHosts` must independently return a released state or absence before host release is verified. The report retains the observed AWS host states.

If release fails or the host is still allocated, cleanup remains incomplete and local recovery state is retained. Correct the AWS error and generate/apply a fresh **Destroy lab** plan to retry release. **Verify cleanup** is read-only. Externally supplied hosts from older snapshots remain explicitly retained.

## Retained resources and limits

- Your source Windows BYOL or official AWS Server AMI and its original backing snapshots are retained. The selected Server AMI is recorded from Terraform state, including partial deployments, rather than from an editable form value. New deployments own their Dedicated Hosts and release them during destruction. A failed release prevents verified cleanup and can continue charges. Older deployments pinned to the supplied-host configuration continue to retain their external hosts; those hosts are listed explicitly and are not automatically imported or released.
- The shared AWS connection, application database/worker volumes, deployment identity, encrypted non-sensitive configuration for reuse, redacted run history and non-secret inventory/report remain. Other deployments are untouched. The original deployment stays closed. **Redeploy lab** opens its saved non-sensitive settings in a new deployment; passwords and Terraform state are not reused.
- AWS Backup vaults, copies unlinked to the inventory or lab namespace, cross-region/account copies, exported evidence, local host/database backups, and provider audit/billing records are outside verification. Untagged resources that were never in state and have no recorded relationship cannot reliably be attributed to this lab.
- This is point-in-time resource absence and logical file/database cleanup. It does **not** establish physical media sanitization or deletion of historical database pages, backups or third-party copies. A successful report should not be described as proof that every copy of the data has been erased.

Known leftovers outside the saved Terraform plan are reported, not automatically deleted. This matters for snapshots or images created manually during investigation. Resolve them using the appropriate AWS/Terraform workflow, then verify again. Unsupported tagged services require an appropriate verification adapter before TerraLabs can produce an all-clear result for that scope.

## Redeploy after cleanup

After verified destruction and local purge, select **Redeploy lab** on the original deployment. The form reuses the cloud connection and saved non-sensitive Terraform inputs, including image profile, sizes, disks, retention, tags and placement. Re-enter passwords, review the current public IP allowlist, and let placement/quota checks complete. A saved zone is selected only when fresh AWS checks still allow it.

**Save & generate plan** creates a new deployment ID with independent state and history, linked to the original. Review and explicitly apply that new plan to provision resources. The previous cleanup report remains available; the old state, guest data and generated credentials are not restored. Redeploy is blocked while cleanup is incomplete, local purge is unfinished or the source has an active job. Locally discarded, never-deployed configurations can also be reused.

Reusable settings are captured at creation and stored encrypted in a separate additive database table. Terraform-declared sensitive variables are excluded. Existing deployments capture settings before cleanup only if their original declarations are available; unknown schemas are not used to guess which fields are secret. At form load, fields removed from the current catalog or newly marked sensitive are excluded again.

The new deployment uses the **current catalog revision**, with a warning when it differs from the source. Review new defaults, validation and ownership rules. Older labs destroyed before this feature have already lost their inputs: the UI recovers only explicit region/image facts from the cleanup inventory and clearly identifies the remaining values as current defaults. It cannot reconstruct the old password or full configuration.

## AWS read permissions

In addition to the permissions already needed for Terraform provisioning/destruction, the worker needs these reads to capture and verify this AWS lab. Apply your account's access policy and conditions; some listing APIs require `Resource: "*"`.

```text
sts:GetCallerIdentity
ec2:DescribeHosts
ec2:DescribeInstances
ec2:DescribeVolumes
ec2:DescribeNetworkInterfaces
ec2:DescribeVpcs
ec2:DescribeSubnets
ec2:DescribeSecurityGroups
ec2:DescribeRouteTables
ec2:DescribeInternetGateways
ec2:DescribeAddresses
ec2:DescribeSnapshots
ec2:DescribeImages
ec2:ListSnapshotsInRecycleBin
ec2:ListImagesInRecycleBin
s3:ListAllMyBuckets
ssm:DescribeParameters
iam:ListRoles
iam:ListInstanceProfiles
iam:GetRole
iam:GetInstanceProfile
tag:GetResources
```

New host provisioning additionally requires `ec2:AllocateHosts`, `ec2:ReleaseHosts`, `ec2:ModifyHosts`, `ec2:CreateTags` and `ec2:DeleteTags` as appropriate for the Terraform lifecycle. Planning reads also include `ec2:DescribeAvailabilityZones`, `ec2:DescribeInstanceTypes` and `ec2:DescribeInstanceTypeOfferings`. Placement suggestions additionally use the optional read-only `cloudtrail:LookupEvents` permission; denial is displayed and never treated as proof of available host capacity. These permissions supplement the existing EC2/VPC/IAM/S3/SSM provisioning policy; this list alone is not a complete deployment policy. The host inherits the deployment's unique `Lab` tag, and Windows explicitly references that host in Terraform so destruction terminates the VM before releasing it.

No Dedicated Host reservation is purchased. AWS bills an On-Demand host from allocation until release, even when it has no running VM. A reservation attached externally can prevent release until its term ends. See [Dedicated Host billing](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/dedicated-hosts-billing.html). Released hosts can still appear in AWS results, so verification accepts explicit released states rather than requiring the record to disappear. See [DescribeHosts](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeHosts.html) and [ReleaseHosts](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_ReleaseHosts.html).

The verifier uses service-specific reads as well as the Resource Groups Tagging API, because the latter does not enumerate untagged resources. Bucket absence uses account bucket inventory; a `HeadBucket` 403/404 is not accepted as proof of deletion. See [GetResources](https://docs.aws.amazon.com/resourcegroupstagging/latest/APIReference/API_GetResources.html), [ListBuckets](https://docs.aws.amazon.com/AmazonS3/latest/API/API_ListBuckets.html) and [HeadBucket](https://docs.aws.amazon.com/AmazonS3/latest/API/API_HeadBucket.html).

EC2 may still return terminated instances, so the checker accepts the explicit `terminated` state. Snapshot/image deletion also requires checking recoverable copies in Recycle Bin. See [TerminateInstances](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_TerminateInstances.html), [ListSnapshotsInRecycleBin](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_ListSnapshotsInRecycleBin.html) and [ListImagesInRecycleBin](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_ListImagesInRecycleBin.html).

## If cleanup is incomplete

1. Review the per-resource results, discovery failures and worker events. Replace expired credentials on the existing cloud connection if needed; the AWS account must remain the same.
2. For a pre-destruction inventory failure, fix read access/connectivity and generate a new destroy plan. For Terraform deletion or host-release failures, retain the workspace, review state and generate a new plan to remove the remaining managed resources. Verify cleanup only reads AWS; use a new destroy plan to retry a host release that Terraform could not complete.
3. For independently created snapshots, backups or other leftovers, review ownership and remove/import them deliberately. A verification run does not delete them.
4. Select **Verify cleanup** again. Local secrets and Terraform recovery files remain until cloud verification passes. If local file removal fails after cloud verification, the persisted purge marker allows retry without recreating infrastructure.
5. After an interrupted worker, stop the worker and confirm its Terraform process exited before recovering the job with the existing recovery endpoint. Then generate a new plan, or rerun cleanup verification if the destruction finished. Do not erase state volumes as a substitute for destroying AWS resources.

Pre-feature deployments with intact Terraform state can capture inventory through **Destroy lab**. If resources were already removed and no inventory/namespace remains, the application cannot reconstruct complete deletion evidence or honestly certify cleanup.

This verification adapter covers the current AWS Windows standalone lab. Future providers and new managed resource types need their own cleanup adapter and ownership rules.
