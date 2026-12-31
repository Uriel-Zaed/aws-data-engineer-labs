"""Products with texts to search for, and the queries of the shop."""

MAPPING = {
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 0,  # a copy needs a second node
        "analysis": {
            "filter": {
                "english_stop": {"type": "stop", "stopwords": "_english_"},
                "english_stemmer": {"type": "stemmer", "language": "english"},
                "shop_words": {"type": "synonym", "synonyms": ["sneaker, trainer => shoe"]},
            },
            "analyzer": {
                "stored": {
                    "tokenizer": "standard",
                    "filter": ["lowercase", "english_stop", "english_stemmer"],
                },
                # Synonyms only for the query: a new one then needs no new index
                "asked": {
                    "tokenizer": "standard",
                    "filter": ["lowercase", "english_stop", "english_stemmer", "shop_words"],
                },
            },
        },
    },
    "mappings": {
        "dynamic": "strict",  # refuse unknown fields instead of guessing their type
        "properties": {
            "sku": {"type": "keyword"},
            "name": {
                "type": "text",
                "analyzer": "stored",
                "search_analyzer": "asked",
                "fields": {"exact": {"type": "keyword"}},
            },
            "description": {"type": "text", "analyzer": "stored", "search_analyzer": "asked"},
            "category": {"type": "keyword"},
            "price_cents": {"type": "integer"},
        },
    },
}

PRODUCTS = [
    dict(zip(("sku", "name", "description", "category", "price_cents"), row, strict=True))
    for row in [
        ("SHO-1", "Running shoes for the road", "Light, with a soft sole.", "shoes", 8900),
        ("SHO-2", "Trail running shoe", "A firm grip on wet ground.", "shoes", 12900),
        ("SHO-3", "Hiking boots", "Waterproof and warm, for long days outside.", "shoes", 15900),
        ("CLO-1", "Wool socks", "Thin enough for running shoes.", "clothes", 1200),
        ("CLO-2", "Rain jacket", "Packs into its own pocket.", "clothes", 6900),
        ("ELE-1", "Wireless headphones", "They stay in place while you run.", "electronics", 7900),
        ("ELE-2", "Desk lamp", "Warm or cold light, with a dimmer.", "electronics", 3900),
        ("KIT-1", "Coffee maker", "Ten cups, with a timer.", "kitchen", 4900),
        ("KIT-2", "Kitchen scale", "Weighs up to five kilograms.", "kitchen", 1900),
        ("GAR-1", "Garden hose", "Twenty metres, does not kink.", "garden", 2900),
        ("GAR-2", "Garden chair", "Folds flat for the winter.", "garden", 4500),
        ("GAM-1", "Chess set", "A wooden board and pieces.", "games", 3500),
    ]
]


def find(text: str) -> dict:
    """Search in both texts. A hit in the name counts three times as much."""
    return {
        "query": {
            "multi_match": {
                "query": text,
                "fields": ["name^3", "description"],
                "fuzziness": "AUTO",  # up to two typos, depending on the length of the word
            }
        }
    }


def find_with_filter(text: str, most_cents: int) -> dict:
    """The filter only says yes or no. It does not change the order of the hits, and is cached."""
    return {
        "query": {
            "bool": {
                "must": [find(text)["query"]],
                "filter": [{"range": {"price_cents": {"lte": most_cents}}}],
            }
        },
        "aggs": {"categories": {"terms": {"field": "category"}}},
    }


def skus(answer: dict) -> list[str]:
    return [hit["_source"]["sku"] for hit in answer["hits"]["hits"]]
