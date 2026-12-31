"""A small OpenSearch client. Every request is signed, so AWS knows which IAM user sends it."""

import json
from urllib.parse import parse_qsl, quote, urlencode

import urllib3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest


class SearchError(Exception):
    def __init__(self, status: int, answer: dict | str):
        super().__init__(f"{status}: {json.dumps(answer)[:300]}")
        self.status, self.answer = status, answer


class Search:
    def __init__(self, url: str, credentials=None, region: str = "us-east-1"):
        self.url, self.credentials, self.region = url.rstrip("/"), credentials, region
        self.http = urllib3.PoolManager()

    def send(self, method: str, path: str, body: dict | bytes | None = None) -> dict | list | str:
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        kind = "application/x-ndjson" if isinstance(body, bytes) else "application/json"
        # AWS encodes a character like a comma before it checks the signature, so do the same
        path, _, query = path.partition("?")
        if query:
            path += "?" + urlencode(parse_qsl(query, keep_blank_values=True), quote_via=quote)
        request = AWSRequest(method, f"{self.url}/{path}", {"Content-Type": kind}, data)
        if self.credentials:
            SigV4Auth(self.credentials, "es", self.region).add_auth(request)
        reply = self.http.request(
            method, request.url, body=data, headers=dict(request.headers), timeout=60
        )
        text = reply.data.decode()
        answer = json.loads(text) if text[:1] in ("{", "[") else text
        if reply.status >= 400:
            raise SearchError(reply.status, answer)
        return answer

    def bulk(self, index: str, documents: list[dict], id: str, routing: str | None = None) -> dict:
        """Send many documents at once. Returns the errors by document id.

        The answer is 200 even if some documents were refused, so it has to be read.
        """
        lines = []
        for document in documents:
            action = {"_id": str(document[id])}
            if routing:
                action["routing"] = str(document[routing])
            lines += [json.dumps({"index": action}), json.dumps(document)]
        answer = self.send("POST", f"{index}/_bulk", ("\n".join(lines) + "\n").encode())
        results = [item["index"] for item in answer["items"]]
        return {r["_id"]: r["error"]["type"] for r in results if "error" in r}

    def exists(self, index: str) -> bool:
        return index in self.indexes()

    def indexes(self) -> set[str]:
        return {row["index"] for row in self.send("GET", "_cat/indices?format=json")}

    def documents_per_shard(self, index: str) -> list[int]:
        shards = self.send("GET", f"_cat/shards/{index}?format=json&h=prirep,docs")
        return sorted((int(s["docs"] or 0) for s in shards if s["prirep"] == "p"), reverse=True)
