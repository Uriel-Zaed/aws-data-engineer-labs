# 08 · Storage and backup

Two servers in two Availability Zones show the difference between EBS and EFS. Then AWS Backup saves a
table and a disk, the demo damages the table, and both are restored and compared with the original data.

```mermaid
flowchart LR
    subgraph ZA[Zone A]
        A[Server A] --- EBS[(EBS volume)]
    end
    subgraph ZB[Zone B]
        B[Server B] --- COPY[(Restored volume)]
    end
    A <-->|NFS over TLS| EFS[(EFS)]
    B <-->|NFS over TLS| EFS
    EBS -->|backup| V[[Backup vault]]
    T[(DynamoDB table)] -->|backup| V
    V -->|restore| COPY
    V -->|restore| T2[(New table)]
```

```bash
make plan P=08   # preview
make demo P=08   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| EFS | Two servers in different zones read and extend the same file |
| EFS over TLS | The same server can mount it with TLS, and is refused without |
| EBS, one server | A volume in use cannot be attached to a second server in the same zone |
| EBS, one zone | A free volume attaches in its own zone, and is refused in another |
| Delete on termination | A server is terminated, and only the volume with the setting off is left |
| Growing a volume | The disk grows while in use. The file system grows only after `xfs_growfs` |
| Backup plan | Configuration only: its tag matches the table and the volume, but not EFS |
| Restore a table | 100 orders are deleted and 50 changed. The restored table equals the original, item by item |
| Restore a volume | It is restored in the other zone, and a file on it has the original checksum |

The scripts that run on the servers are in [server_shell.py](server_shell.py), and the backup
operations in [backup_ops.py](backup_ops.py).

[The tests](../../tests/test_08_storage_and_backup.py) cover the comparison and the cleanup locally.
Mounting, attaching, backups and restores can only be proven by AWS.

## Result

Run on 2026-12-28 in `us-east-1`: all 22 checks passed. Deploying, testing and destroying took 16 minutes in
total, and nothing was left running. Both restores were much faster than expected.

`make leftovers` still listed about 30 deleted resources right after the run, because AWS updates its tag
index late. Looking them up directly showed that they were gone, apart from servers in the state `terminated`.

## Running commands without SSH

The demo uses **Systems Manager Run Command**. Its agent is already in the Amazon Linux image and only
makes outbound HTTPS calls, so the servers have no key pair and their security group has no inbound
rules. They have a public IP address, because that is the cheapest way out: a NAT gateway or
three VPC endpoints would cost several times more per hour. User data was the alternative, but it runs
once at boot and returns no result.

The servers are `t4g.micro`, not the smaller `t4g.nano`: installing the EFS mount helper with `dnf` is
tight in 512 MB of memory, and the difference is less than half a cent per hour each. The helper is not
in the image. Plain NFS would work without it, but not over TLS.

## Cleaning up what Terraform does not know

`terraform destroy` removes only what Terraform created. The backups, the restored table, the restored
volume and the short-lived third server are created by the demo, so [demo_cleanup.py](demo_cleanup.py)
removes them. It looks them up in AWS, and runs before the demo and after it, also after an error or
Ctrl-C.

A restore cannot be cancelled. If one is running, the cleanup waits for it, up to 75 minutes, and
ignores further Ctrl-C presses. If something still cannot be removed, the demo says so and fails.
`make leftovers` lists what is tagged; a restored table gets its tags only after the restore, so after a
hard kill also look for tables called `de-labs-restored-*`. The next `make up P=08` and `make run P=08`
remove the remains of an earlier run first.

## Worth remembering

- **EBS is a disk, EFS is a shared folder.** A volume belongs to one zone and normally one instance
  (io1 and io2 have Multi-Attach). EFS is regional, Linux only, and costs more per GB, but you pay only
  for what is stored.
- **To move a volume to another zone**, take a snapshot and restore it there.
- **Delete on termination:** the root volume goes with the instance by default. For other volumes the
  default depends on how they were added (console, CLI, or later), so set it explicitly.
- **A volume can grow but not shrink.** Since January 2026 the limit is 4 changes in 24 hours, and each
  must finish before the next. Older material still says to wait 6 hours.
- **A restore creates a new resource.** The application must be pointed at it. A restored DynamoDB table
  also loses its tags, TTL, streams, auto scaling and point-in-time recovery settings.
- **A vault with backups in it cannot be deleted.** Terraform needs `force_destroy` for that.

### Vault Lock, explained but not used

Vault Lock makes backups write-once: nobody can delete them early or shorten their retention.

| Mode | Who can remove the lock |
|---|---|
| Governance | Users with the right IAM permissions |
| Compliance | Anyone with permission during a grace period of at least 3 days. After that nobody, not even root or AWS |

In compliance mode the backups stay, and are billed, until they expire. That is the point of the feature,
and the reason why this repo does not contain a lock at all.

## Cost

An estimated $0.05 or less per run, mostly two small servers and their public IP addresses at about $0.03
per hour. The restores decide how long it takes: AWS promises no times. Our run
took 16 minutes, but a restore can take much longer.
