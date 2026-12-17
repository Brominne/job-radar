"""Source adapters: one per company (or per company career system).

An adapter provides:
    key, name, kind, method, coverage          # identity + a human note on what we can see
    regions                                    # ISO country codes this source is crawled for (default: SCOPE_COUNTRY)
    list_postings(client, state) -> ListingResult | None   # None = listing unchanged (HTTP 304)
    fetch_detail(client, listing) -> dict | None           # only for adapters whose list lacks details;
                                                           # None means the posting is gone

Every adapter limits itself to the configured country (Singapore). The parsed
record dict uses the column names of the jobs table, plus 'locations' (list of
dicts: label, city, region, country), 'tags' (list of str) and 'body_text'.
Build it with common.make_record().
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Listing:
    external_id: str
    url: str
    lastmod: str | None = None
    title_hint: str | None = None
    record: dict | None = None     # full parsed record when the list API already has it


@dataclass
class ListingResult:
    listings: list                  # in-scope postings seen this run
    complete: bool = True           # True: listings is the whole in-scope set, so absent ones get closed
    alive: dict | None = None       # optional {external_id: lastmod} of postings known to still exist
    scope_total: int | None = None  # how many in-scope postings the site says exist
    note: str | None = None         # anything worth showing in the crawl log
    warnings: list = field(default_factory=list)


class ParseError(Exception):
    pass


def registry():
    """key -> factory. Imported lazily so one broken adapter cannot break the rest."""
    from . import catalog
    return catalog.SOURCES


def get_source(key: str):
    reg = registry()
    if key not in reg:
        raise KeyError(f"unknown source {key!r}; known: {', '.join(reg)}")
    return reg[key]()


def regions_of(adapter) -> list:
    """Countries a source is crawled for. Every source is Singapore-only today; a source that later covers more
    countries declares regions = ["SG", "MY", ...] and filters its listing for all of them."""
    from .common import SCOPE_COUNTRY
    return list(getattr(adapter, "regions", None) or [SCOPE_COUNTRY])


def all_keys():
    return list(registry())
