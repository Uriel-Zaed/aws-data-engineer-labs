# 12 · File transfers

Two partners deliver order files over SFTP, as they have for years. AWS Transfer Family puts the files straight
into S3, and AWS DataSync keeps a copy in a second bucket up to date.

```mermaid
flowchart LR
    A[Partner alpha] -->|SFTP and SSH key| T[Transfer Family<br>server]
    B[Partner beta] -->|SFTP and SSH key| T
    T --> L[(S3 landing<br>partners/alpha/<br>partners/beta/)]
    L -->|only what changed| D[DataSync task]
    D --> K[(S3 lake<br>from-partners/)]
    T -.-> W[CloudWatch Logs]
```

```bash
make plan P=12   # preview
make demo P=12   # deploy, test, destroy
```

The demo uses the `sftp` program of your computer, which comes with macOS and most Linux systems.

## What the demo proves

| Feature | Test |
|---|---|
| Delivery | Files sent with the ordinary `sftp` program are in S3, unchanged to the last byte |
| Host key | The server shows the key that AWS says it has |
| Own folder | Each partner sees their folder as the whole disk, and cannot fetch files of the other |
| Sign-in | An unknown key is refused, and so is the key of the other partner |
| Rights | A partner cannot delete what was delivered |
| First copy | DataSync copies every finished file, and skips one that is still being uploaded |
| Second copy | Nothing changed, so nothing is copied |
| Third copy | A changed, a finished and a deleted file are followed, and the rest is not written again |

- [sftp.tf](terraform/sftp.tf) is the server with its users, and [datasync.tf](terraform/datasync.tf) the copy
- [access.tf](terraform/access.tf) has one role for each partner
- [sftp.py](sftp.py) plays the partners

The private keys are made for each run in a temporary folder, and never reach AWS or Terraform.

[The tests](../../tests/test_12_file_transfers.py) check the helpers with the real SSH programs. The server, the
roles and DataSync can only be proven by AWS.

## Result

Run on 2026-12-28 in `us-east-1`: all 14 checks passed. Deploying, testing and destroying took 13 minutes in
total, and nothing was left running.

| DataSync run | Copied | Duration, as DataSync reports it |
|---|---|---|
| First, 4 files | 65,227 bytes | 9 seconds |
| Second, nothing changed | 0 bytes | 9 seconds |
| Third, one file changed, one finished, one deleted | 43,258 bytes | 6 seconds |

The second run took as long as the first, because comparing both sides is most of the work with files this
small. Creating the SFTP server took 2 minutes 48 seconds.

## Which service moves the data?

| Situation | Service |
|---|---|
| Partners send files over SFTP, FTPS, FTP or AS2 | Transfer Family |
| Many files, from on premises or between storage services, once or on a schedule | DataSync |
| A database that stays in use | DMS ([project 11](../11-database-migration)) |
| The network is too slow for the amount of data | Snowball |
| New objects should appear in another bucket within minutes | S3 Replication |

DataSync works on a schedule, at most every hour. It does not react to single files.

## Worth remembering

- **Transfer Family stores in S3 or EFS.** Users come from the service itself, a directory, or a provider of your
  own through Lambda or API Gateway.
- **Two layers protect a folder:** the logical directory hides the rest, and the IAM role forbids it.
- **Partners often need fixed IP addresses or a private network.** An endpoint inside a VPC offers Elastic IP
  addresses and security groups. The public endpoint used here has neither.
- **S3 cannot rename.** The service copies the object and deletes the old one, so a rename needs the right to
  delete. Here only names ending in `.part` may be deleted.
- **DataSync needs an agent** for storage outside AWS, such as NFS or SMB. Between AWS services it needs none.
- **DataSync keeps metadata** such as permissions and times, checks what it copied, and can limit its bandwidth.
- **It does not delete unless told to.** `preserve_deleted_files = "REMOVE"` makes a mirror, which also copies
  mistakes. That is not a backup.

## Cost

An estimated $0.15 or less per run. The SFTP server costs $0.30 for every hour it exists, even when it is stopped
or unused, which would be about $219 a month. Only deleting it ends that.

DataSync costs $0.0125 per GB in Basic mode. **Enhanced mode costs $0.55 for every run**, no matter how small, so
the four files of this demo would cost $1.65 for three runs instead of almost nothing.
