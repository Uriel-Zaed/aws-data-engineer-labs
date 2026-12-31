"""Add or remove one administrator of Lake Formation, and leave every other setting alone.

Terraform calls this: python admin.py add|remove <ARN of a user or role>
"""

import sys
import time

import boto3

from labs_common.checks import wait_until


def change(client, action: str, arn: str) -> None:
    settings = client.get_data_lake_settings()["DataLakeSettings"]
    others = [
        admin for admin in settings["DataLakeAdmins"] if admin["DataLakePrincipalIdentifier"] != arn
    ]
    was_admin = len(others) < len(settings["DataLakeAdmins"])
    if action == "add":
        if was_admin:
            # Then "remove" would later take away something that this project did not give.
            raise SystemExit(
                f"{arn} is an administrator already. Remove that first, or use another"
            )
        wanted = [*settings["DataLakeAdmins"], {"DataLakePrincipalIdentifier": arn}]
    else:
        wanted = others
    # This call replaces all settings, so everything else has to go back as it came.
    client.put_data_lake_settings(DataLakeSettings={**settings, "DataLakeAdmins": wanted})

    def done() -> bool:
        now = client.get_data_lake_settings()["DataLakeSettings"]["DataLakeAdmins"]
        return (arn in [admin["DataLakePrincipalIdentifier"] for admin in now]) == (action == "add")

    wait_until(done, "the list of administrators to change")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("add", "remove"):
        raise SystemExit(__doc__)
    change(boto3.client("lakeformation"), sys.argv[1], sys.argv[2])
    if sys.argv[1] == "add":
        time.sleep(10)  # the list is there, but the rights can take a moment longer
    print(f"Lake Formation administrator: {sys.argv[1]} done")
