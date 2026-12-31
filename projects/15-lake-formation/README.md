# 15 · Lake Formation

Two analysts run the same query on the same table and get different answers. IAM gives both of them exactly the
same rights. The difference comes from Lake Formation, which controls access to rows and columns.

```mermaid
flowchart LR
    R[Regional analyst] --> A[Athena]
    M[Marketing analyst] --> A
    A -->|may this person see this?| L{{Lake Formation}}
    L -->|only rows of one country| A
    L -->|everything labeled public| A
    L -->|short-lived access| S[(S3 files)]
    R -.->|refused| S
    M -.->|refused| S
```

```bash
make plan P=15   # preview
make demo P=15   # deploy, test, destroy
```

## What the demo proves

| Feature | Test |
|---|---|
| The IAM default | A filter exists, but the analyst sees every row until the default is switched off |
| Row filter | The regional analyst gets one country, without a `WHERE` in the query |
| Column security | For the marketing analyst, the column `email` does not exist |
| Tags | A table that no grant mentions is readable, because it inherits the label of its database |
| Changing a tag | A new label hides a column, and no grant has to change |
| IAM is not enough | A table is refused, although IAM would allow it |
| No way around | Nobody can read the files in S3 directly |

- [lakeformation.tf](terraform/lakeformation.tf) has the filter, the labels and the grants
- [access.tf](terraform/access.tf) has the IAM side: two analysts with equal rights, and the role that reads the files
- [admin.py](admin.py) adds you as administrator, and removes you again

## Result

Run on 2026-12-31 in `us-east-1`: all 11 checks passed. Deploying, testing and destroying took 2 minutes in total,
nothing was left running, and the settings of the account were the same as before.

Both analysts asked how many customers there are in each country:

| | BR | DE | GB | IL | NZ | US |
|---|---|---|---|---|---|---|
| Regional, before the IAM default was switched off | 25 | 106 | 79 | 35 | 6 | 249 |
| Regional, after that | | 106 | | | | |
| Marketing | 25 | 106 | 79 | 35 | 6 | 249 |

Lake Formation does not say "access denied" in Athena. What you may not see looks as if it did not exist:

- A hidden column: `Column 'email' cannot be resolved or requester is not authorized to access requested resources`
- A hidden table: `Table 'awsdatacatalog.de_labs_lakeformation.products' does not exist`

A first attempt failed while deploying, because of a bug in the Terraform provider. The way around it is in
[lakeformation.tf](terraform/lakeformation.tf).

## This project changes a setting of the account

Lake Formation has one list of administrators per account, and only they may create labels and filters. While this
project is deployed, whoever deployed it is on that list. Everything else stays as it is.

Terraform has a resource for this, `aws_lakeformation_data_lake_settings`. It is not used here on purpose: it
replaces the whole list, and `destroy` also removes the defaults for new databases and tables of the account.

## Named grants or tags?

| | Named grants | Tags (LF-TBAC) |
|---|---|---|
| A grant says | This person may read this table | This person may read what is labeled `public` |
| New tables | Need a new grant | Are covered at once |
| Rows | Data filters can select them | Only whole tables and columns |
| Good for | A few tables, exceptions | Many tables and teams |

## Worth remembering

- **Both have to say yes.** IAM must allow the call, including `lakeformation:GetDataAccess`, and Lake Formation
  must grant the data.
- **`IAMAllowedPrincipals`** is the default that keeps old setups working: everybody with IAM rights sees everything.
  Until it is revoked from a table, filters and grants have no effect.
- **Register the S3 location**, and take away direct S3 rights. Otherwise people can go around Lake Formation.
- **A row filter plus a column list** is called cell-level security.
- **Filters can only grant `SELECT`**, and they do not apply to views.
- **Tags are inherited** from database to table to column, and can be replaced at each level.
- **Query results are ordinary files.** Lake Formation does not protect them, so separate them with workgroups and IAM.
- **Hybrid access mode** lets Lake Formation apply to some people only, which helps when moving a running system.

## Cost

Less than $0.01 per run. Lake Formation is free. Athena bills each query for at least 10 MB, which is $0.00005.
