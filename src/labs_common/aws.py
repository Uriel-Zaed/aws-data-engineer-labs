"""AWS helpers shared by the demos."""

import boto3

from labs_common.checks import error_code, wait_until


def assume_role(
    role_arn: str, region: str, timeout: float = 120, tags: dict[str, str] | None = None
) -> boto3.Session:
    """Sign in as a role for 15 minutes. A role that was just created can take a moment to work.

    Tags are attached to the session, and IAM policies can refer to them.
    """
    request = {"RoleArn": role_arn, "RoleSessionName": "demo", "DurationSeconds": 900}
    if tags:
        request["Tags"] = [{"Key": key, "Value": value} for key, value in tags.items()]
    sts = boto3.client("sts", region_name=region)
    reply = {}

    def assume() -> bool:
        def call() -> None:
            reply.update(sts.assume_role(**request))

        return error_code(call) is None

    wait_until(assume, "the role to become usable", timeout=timeout)
    keys = reply["Credentials"]
    return boto3.Session(
        aws_access_key_id=keys["AccessKeyId"],
        aws_secret_access_key=keys["SecretAccessKey"],
        aws_session_token=keys["SessionToken"],
        region_name=region,
    )
