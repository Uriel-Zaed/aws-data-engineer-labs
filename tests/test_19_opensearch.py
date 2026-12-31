"""Test project 19. The demo itself runs against a local OpenSearch, if OPENSEARCH_URL names one.

It needs the plugins opensearch-job-scheduler and opensearch-index-management.
Everything in that OpenSearch is deleted first.
"""

import importlib.util
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import products
import pytest
from botocore.credentials import Credentials
from search import Search, SearchError

PROJECT = Path(__file__).parent.parent / "projects/19-opensearch"
spec = importlib.util.spec_from_file_location("opensearch_demo", PROJECT / "demo.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


@pytest.fixture
def server():
    """Remembers every request, and gives the prepared answers."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            server.requests.append((self.command, self.path, dict(self.headers), body))
            status, answer = server.answers.pop(0)
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(answer).encode())

        do_POST = do_PUT = do_GET  # noqa: N815

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.requests, server.answers = [], []
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


def test_requests_are_signed(server):
    server.answers = [(200, {"ok": True})]
    assert Search(server.url, Credentials("KEY", "secret")).send("GET", "x?a=1") == {"ok": True}
    method, path, headers, _ = server.requests[0]
    assert (method, path) == ("GET", "/x?a=1")
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=KEY/")
    assert "/us-east-1/es/aws4_request" in headers["Authorization"]


def test_the_address_is_encoded_the_way_aws_checks_it(server):
    server.answers = [(200, {})]
    Search(server.url, Credentials("KEY", "secret")).send("GET", "x?h=a,b c&pretty=")
    assert server.requests[0][1] == "/x?h=a%2Cb%20c&pretty="


def test_a_refused_request_raises(server):
    server.answers = [(403, {"Message": "no"})]
    with pytest.raises(SearchError) as error:
        Search(server.url).send("GET", "x")
    assert error.value.status == 403


def test_bulk_finds_the_errors_in_a_successful_answer(server):
    bad = {"index": {"_id": "2", "error": {"type": "mapper_parsing_exception"}}}
    server.answers = [(200, {"errors": True, "items": [{"index": {"_id": "1"}}, bad]})]
    documents = [{"id": 1, "customer": 7}, {"id": 2, "customer": 8}]
    errors = Search(server.url).bulk("things", documents, id="id", routing="customer")
    assert errors == {"2": "mapper_parsing_exception"}
    _, path, headers, body = server.requests[0]
    assert path == "/things/_bulk" and headers["Content-Type"] == "application/x-ndjson"
    lines = [json.loads(line) for line in body.splitlines()]
    assert lines[:2] == [{"index": {"_id": "1", "routing": "7"}}, documents[0]]
    assert body.endswith(b"\n")


def test_every_product_fits_the_mapping():
    fields = set(products.MAPPING["mappings"]["properties"])
    assert all(set(product) == fields for product in products.PRODUCTS)
    assert len({product["sku"] for product in products.PRODUCTS}) == len(products.PRODUCTS) == 12


@pytest.mark.skipif("OPENSEARCH_URL" not in os.environ, reason="needs a local OpenSearch")
def test_the_whole_demo_with_a_local_opensearch(monkeypatch):
    url = os.environ["OPENSEARCH_URL"]
    assert url.startswith("http://127.0.0.1:"), "this test deletes all indexes"
    search = Search(url)
    for index in search.indexes():
        if not index.startswith("."):
            search.send("DELETE", index)
    try:
        search.send("DELETE", "_plugins/_ism/policies/delete-old-logs")
    except SearchError as error:
        assert error.status == 404
    monkeypatch.setattr(demo, "terraform_outputs", {PROJECT: {"url": url}}.__getitem__)
    monkeypatch.setattr(demo.boto3.Session, "get_credentials", lambda self: None)
    monkeypatch.setattr(demo, "check_access", lambda url: None)  # that is a feature of AWS
    demo.main()
