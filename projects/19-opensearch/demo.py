"""Search products, look inside the shards, and let old indexes disappear: make demo P=19"""

import json
import time
from pathlib import Path

import boto3
import products
from search import Search, SearchError

from labs_common.checks import expect, terraform_outputs, wait_until
from labs_common.store import generate

REGION = "us-east-1"
ORDERS = 10_000
DELETE_OLD_LOGS = {
    "policy": {
        "description": "Delete logs after a while",
        "default_state": "keep",
        "states": [
            {
                "name": "keep",
                "actions": [],
                # One minute, so that the demo can wait for it. Usually it would be 30 days ("30d")
                "transitions": [
                    {"state_name": "delete", "conditions": {"min_index_age": "1m"}},
                ],
            },
            {"name": "delete", "actions": [{"delete": {}}], "transitions": []},
        ],
        # New indexes with such a name get this policy by themselves
        "ism_template": [{"index_patterns": ["logs-*"], "priority": 1}],
    }
}


def refused(action) -> int | None:
    """The status code if the request is refused, otherwise None."""
    try:
        action()
    except SearchError as error:
        return error.status
    return None


def create_logs(search: Search) -> None:
    """Runs first, because the policy needs some minutes in the background."""
    try:  # every minute instead of every five
        fast = {"persistent": {"plugins.index_state_management.job_interval": 1}}
        search.send("PUT", "_cluster/settings", fast)
    except SearchError as error:
        print(f"    the policy will only be checked every 5 minutes or more ({error.status})")
    search.send("PUT", "_plugins/_ism/policies/delete-old-logs", DELETE_OLD_LOGS)
    settings = {"settings": {"number_of_shards": 1, "number_of_replicas": 0}}
    search.send("PUT", "logs-2026-01", settings)
    search.bulk("logs-2026-01", [{"id": 1, "message": "started"}], id="id")


def check_access(url: str) -> None:
    print("somebody without a signature tries to read")
    expect(refused(lambda: Search(url).send("GET", "_cat/indices")) == 403, "AWS refuses (403)")


def check_search(search: Search) -> None:
    print("a shop with 12 products")
    search.send("PUT", "products", products.MAPPING)
    wrong = {"sku": "BAD-1", "name": "Broken", "price_cents": "cheap"}
    errors = search.bulk("products", [*products.PRODUCTS, wrong], id="sku")
    search.send("POST", "products/_refresh")
    count = search.send("GET", "products/_count")["count"]
    expect(
        (list(errors), count) == (["BAD-1"], 12),
        "bulk: one product was refused, the other 12 were stored, and the answer was still 200",
    )

    def find(query: dict) -> list[str]:
        found = products.skus(search.send("POST", "products/_search", query))
        return found

    exact = find({"query": {"term": {"name.exact": "run shoes"}}})
    found = find(products.find("run shoes"))
    print(f"    'run shoes' finds {found}")
    expect(
        exact == [] and set(found[:2]) == {"SHO-1", "SHO-2"},
        "'run shoes' finds the running shoes first, although no product has this name",
    )
    expect("CLO-1" in found[2:], "the socks come later: they only mention running shoes")
    expect(find(products.find("headfones"))[:1] == ["ELE-1"], "'headfones' finds the headphones")
    expect(
        set(find(products.find("sneakers"))[:2]) == {"SHO-1", "SHO-2"},
        "'sneakers' finds shoes, because the shop said that they are the same",
    )
    answer = search.send("POST", "products/_search", products.find_with_filter("run shoes", 9000))
    categories = {b["key"]: b["doc_count"] for b in answer["aggregations"]["categories"]["buckets"]}
    print(f"    up to $90: {products.skus(answer)}, {categories}")
    expect(
        "SHO-2" not in products.skus(answer) and categories["shoes"] == 1,
        "with a filter for the price, the same request also counts the hits per category",
    )


def check_refresh(search: Search) -> None:
    print("a new product, while the index does not refresh by itself")
    search.send("PUT", "products/_settings", {"index": {"refresh_interval": "-1"}})
    new = {"sku": "GAM-2", "name": "Domino", "description": "28 tiles.", "category": "games"}
    search.send("PUT", "products/_doc/GAM-2", new)
    by_id = search.send("GET", "products/_doc/GAM-2")["found"]
    before = products.skus(search.send("POST", "products/_search", products.find("domino")))
    search.send("POST", "products/_refresh")
    after = products.skus(search.send("POST", "products/_search", products.find("domino")))
    expect(
        by_id and before == [] and after == ["GAM-2"],
        "its id finds it at once, but a search only after a refresh (normally every second)",
    )


def check_shards(search: Search) -> None:
    print(f"{ORDERS:,} orders in an index with 3 shards")
    table = generate(ORDERS).orders[["order_id", "customer_id", "total_cents"]]
    orders = json.loads(table.to_json(orient="records"))
    three = {"settings": {"number_of_shards": 3, "number_of_replicas": 0}}
    for index, routing in (("orders-by-id", None), ("orders-by-customer", "customer_id")):
        search.send("PUT", index, three)
        for start in range(0, ORDERS, 5000):
            errors = search.bulk(index, orders[start : start + 5000], "order_id", routing)
            expect_none(errors)
        search.send("POST", f"{index}/_refresh")
    even = search.documents_per_shard("orders-by-id")
    uneven = search.documents_per_shard("orders-by-customer")
    print(f"    spread by order: {even}, by customer: {uneven}")
    expect(max(even) < 0.4 * ORDERS, "spread by order id, all shards have about the same size")
    one = {"query": {"term": {"customer_id": 1}}, "size": 0, "track_total_hits": True}
    all_shards = search.send("POST", "orders-by-id/_search", one)
    one_shard = search.send("POST", "orders-by-customer/_search?routing=1", one)
    expect(
        (all_shards["_shards"]["total"], one_shard["_shards"]["total"]) == (3, 1)
        and all_shards["hits"]["total"] == one_shard["hits"]["total"],
        "spread by customer, a search for one customer only asks 1 shard instead of 3",
    )
    expect(max(uneven) > 0.45 * ORDERS, "but the shard of the biggest customer is far too big")


def expect_none(errors: dict) -> None:
    if errors:
        raise SystemExit(f"FAILED: refused documents: {dict(list(errors.items())[:5])}")


def check_new_shards(search: Search) -> None:
    print("the orders need another number of shards")
    use = [{"add": {"index": "orders-by-id", "alias": "orders"}}]
    search.send("POST", "_aliases", {"actions": use})
    more = {"index": {"number_of_shards": 2}}
    expect(
        refused(lambda: search.send("PUT", "orders-by-id/_settings", more)) == 400,
        "the number of primary shards of an index is fixed",
    )
    two = {"settings": {"number_of_shards": 2, "number_of_replicas": 0}}
    search.send("PUT", "orders-v2", two)
    copy = {"source": {"index": "orders"}, "dest": {"index": "orders-v2"}}
    search.send("POST", "_reindex?refresh=true", copy)
    swap = [
        {"remove": {"index": "orders-by-id", "alias": "orders"}},
        {"add": {"index": "orders-v2", "alias": "orders"}},
    ]
    search.send("POST", "_aliases", {"actions": swap})
    expect(
        search.send("GET", "orders/_count")["count"] == ORDERS
        and len(search.documents_per_shard("orders")) == 2,
        "a copy with 2 shards takes over the alias, and nobody has to change a query",
    )


def check_replicas(search: Search) -> None:
    print("the products get a second copy")

    def health(replicas: int, wanted: str) -> str:
        search.send("PUT", "products/_settings", {"index": {"number_of_replicas": replicas}})

        def reached() -> bool:
            return search.send("GET", "_cluster/health/products")["status"] == wanted

        wait_until(reached, f"the state {wanted}", timeout=60)
        return wanted

    health(1, "yellow")
    expect(True, "yellow: a copy never goes to the same node, and there is only one")
    health(0, "green")
    expect(True, "green again without the copy")


def check_old_logs(search: Search) -> None:
    print("waiting for the policy to delete the old logs")
    start, last = time.monotonic(), None

    def gone() -> bool:
        nonlocal last
        try:
            answer = search.send("GET", "_plugins/_ism/explain/logs-2026-01")
        except SearchError:  # there is nothing to explain when the index is gone
            return not search.exists("logs-2026-01")
        now = answer.get("logs-2026-01") or {}
        step = now.get("info", {}).get("message")
        if step and step != last:
            last = step
            print(f"    after {(time.monotonic() - start) / 60:.0f} minutes: {step}")
        return not search.exists("logs-2026-01")

    wait_until(gone, "the logs to go", timeout=1800, interval=10)
    print(f"    gone after another {(time.monotonic() - start) / 60:.0f} minutes")
    kept = {"products", "orders-by-id", "orders-by-customer", "orders-v2"}
    expect(kept <= search.indexes(), "only the logs are gone, all other indexes are still there")


def main() -> None:
    url = terraform_outputs(Path(__file__).parent)["url"]
    search = Search(url, boto3.Session().get_credentials(), REGION)
    print("    version", search.send("GET", "")["version"]["number"])
    create_logs(search)
    check_access(url)
    check_search(search)
    check_refresh(search)
    check_shards(search)
    check_new_shards(search)
    check_replicas(search)
    check_old_logs(search)
    print("\nAll checks passed.")


if __name__ == "__main__":
    main()
