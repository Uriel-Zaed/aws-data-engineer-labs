import pytest
from botocore.exceptions import ClientError

from labs_common.checks import error_code, expect, wait_until


def test_expect_stops_on_a_false_claim():
    expect(True, "fine")
    with pytest.raises(SystemExit, match="FAILED: wrong"):
        expect(False, "wrong")


def test_error_code_reports_aws_errors_only():
    def denied():
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")

    assert error_code(denied) == "AccessDenied"
    assert error_code(lambda: "fine") is None
    with pytest.raises(ZeroDivisionError):
        error_code(lambda: 1 / 0)


def test_wait_until_returns_the_first_real_result():
    results = iter([None, "", "ready"])
    assert wait_until(lambda: next(results), "it", interval=0) == "ready"


def test_wait_until_gives_up():
    with pytest.raises(SystemExit, match="waiting for it"):
        wait_until(lambda: False, "it", timeout=0, interval=0)
