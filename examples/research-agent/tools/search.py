"""Deterministic example tool; no network calls or external service credentials."""


def search(query: str, max_results: int = 5):
    return {
        "query": query,
        "items": [{"title": "Reference result", "uri": "example://paper"}][
            :max_results
        ],
    }
