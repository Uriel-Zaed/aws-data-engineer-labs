"""The Lambda function behind the SQL function f_mask_email.

" Ann@Shop.Example" becomes "a***@shop.example".

Redshift sends many rows in one call and expects as many results, in the same order. Interface:
https://docs.aws.amazon.com/redshift/latest/dg/udf-creating-a-lambda-sql-udf.html
"""

import json


def mask(email: str) -> str:
    """Hide the name but keep the domain, in lower case and without spaces around it."""
    name, at, domain = email.strip().lower().partition("@")
    if not (name and at and domain) or "@" in domain:
        raise ValueError("not an email address")
    return f"{name[0]}***@{domain}"


def handler(event: dict, _context: object) -> str:
    results = []
    for number, row in enumerate(event["arguments"], start=1):
        # A row is a list of arguments. Redshift may also send a whole row as null.
        # Anything but one argument is a bug in the SQL definition, and is left to crash.
        (email,) = [None] if row is None else row
        try:
            results.append(None if email is None else mask(email))
        except ValueError as error:
            # Fails the query with this message. It names the row, because the value is personal.
            message = f"{error}: row {number} of {len(event['arguments'])}"
            return json.dumps({"success": False, "error_msg": message})
    return json.dumps({"success": True, "num_records": len(results), "results": results})
