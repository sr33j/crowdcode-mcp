"""The index, directory and catalogs as they were, so CI can rank the evaluation set offline.

`snapshot.json` holds what the index search reads (`offerings.load_rows`:
every offering's listing, schema field names, prices, networks, payer counts,
capability classification and reliability), and, for the live fallback,
every directory listing, CrowdCode's evidence for every endpoint the live
searches return, the networks each service was seen on, the mpp.dev catalog,
and the Coinbase Bazaar's answer to each case's query. `offline_search()`
runs the real `find_services` over it with the real model and a fixed seed,
so CI scores exactly the ranking production would serve for that index;
`offline_search(live=True)` runs the live federated fallback. Everything in
it is public: what the catalogs list and what CrowdCode's reliability pages
and `/api/services` publish.

Rebuild it with `python scripts/search_eval.py --snapshot` (DATABASE_URL; the
catalogs are fetched live) when the directory has moved on, and say in the
pull request how recall moved.
"""

from __future__ import annotations

import gzip
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from crowdcode.search_eval import route_key

SNAPSHOT_PATH = Path(__file__).with_name("snapshot.json.gz")


def _compact_cdp(payload: Any) -> dict[str, Any]:
    resources = []
    for resource in (payload or {}).get("resources") or (payload or {}).get("items") or []:
        bazaar = (resource.get("extensions") or {}).get("bazaar") or {}
        info = bazaar.get("info") or {}
        resources.append({
            "resource": resource.get("resource"),
            "description": resource.get("description"),
            "extensions": {"bazaar": {"name": bazaar.get("name"), "description": bazaar.get("description"),
                                      "info": {"input": {"method": (info.get("input") or {}).get("method")}}}},
            "accepts": [{k: a.get(k) for k in ("network", "asset", "scheme", "amount", "maxAmountRequired", "extra")}
                        for a in resource.get("accepts") or [] if isinstance(a, dict)],
            "quality": {"l30DaysUniquePayers": (resource.get("quality") or {}).get("l30DaysUniquePayers")},
        })
    return {"resources": resources}


def _compact_mpp(catalog: Any) -> dict[str, Any]:
    keep = ("name", "serviceUrl", "description", "status", "tags", "categories")
    services = []
    for service in (catalog or {}).get("services") or []:
        item = {k: service.get(k) for k in keep}
        item["endpoints"] = [{
            "method": e.get("method"), "path": e.get("path"), "description": e.get("description"),
            "payment": {k: (e.get("payment") or {}).get(k) for k in ("method", "intent", "currency", "decimals", "amount")},
        } for e in service.get("endpoints") or [] if isinstance(e, dict)]
        services.append(item)
    return {"services": services}


def build_snapshot(path: Path = SNAPSHOT_PATH, overlay: Path | None = None, keep_catalogs: bool = False) -> dict[str, int]:
    """Read the live directory (DATABASE_URL) and catalogs into `snapshot.json.gz`.

    ``overlay``: a `fill_listing_descriptions.py --report` file whose
    descriptions are used where the directory has none yet (a dry run).
    ``keep_catalogs``: keep the snapshot's catalog answers and refresh only
    the directory, so a comparison changes one thing at a time.
    """
    from crowdcode import discovery, offerings
    from crowdcode.db import connect
    from crowdcode.networks import fetch_service_networks
    from crowdcode.search_eval import load_cases

    cases = load_cases()
    catalogs = discovery.CatalogClient()
    previous = load_snapshot(path) if keep_catalogs and path.exists() else {"cdp": {}}
    cdp = {}
    for case in cases:
        kept = previous["cdp"].get(case["query"])
        cdp[case["query"]] = kept if kept is not None else _compact_cdp(catalogs.cdp_search(case["query"]))
    mpp = previous.get("mpp") or _compact_mpp(catalogs.mpp_catalog())
    with connect() as conn:
        rows = [dict(r) for r in discovery.directory_rows(conn)]
        networks = fetch_service_networks(conn)
        index = _jsonable(offerings.load_rows(conn))
    extra = {}
    if overlay:
        for line in Path(overlay).read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            extra[item["service_id"]] = item
    for row in rows:
        found = extra.get(row["id"])
        if found and not row.get("description"):
            row["description"] = found.get("description")
            row["listing_text"] = found.get("listing_text")
    endpoints = {e for r in rows if (e := discovery._endpoint(r.get("canonical_endpoint")))}
    for payload in cdp.values():
        endpoints |= {c.endpoint for c in discovery.cdp_candidates(payload, discovery.DEFAULT_NETWORKS)}
    for service in mpp["services"]:
        for item in service["endpoints"]:
            if (url := discovery._endpoint(str(service.get("serviceUrl") or "").rstrip("/") + str(item.get("path") or ""))):
                endpoints.add(url)
    with connect() as conn:
        evidence = {k: {f: (float(v) if f in ("score", "n_eff") and v is not None else v) for f, v in row.items()}
                    for k, row in discovery.evidence_by_endpoint(conn, sorted(endpoints)).items()}
    snapshot = {
        "taken_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "directory": [{k: row.get(k) for k in ("id", "name", "directory_slug", "canonical_endpoint", "payment_provider",
                                                "description", "listing_text", "review_pros")} for row in rows],
        "networks": {k: {"networks": v.get("networks", [])} for k, v in networks.items()},
        "evidence": evidence,
        "mpp": mpp,
        "cdp": cdp,
        "index": index,
    }
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(snapshot, handle, sort_keys=True, separators=(",", ":"))
    return {"listings": len(rows), "evidence": len(evidence), "cdp_queries": len(cdp),
            "mpp_services": len(mpp["services"]), "offerings": len(index["resources"]), "bytes": path.stat().st_size}


def _jsonable(value: Any) -> Any:
    from decimal import Decimal

    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def load_snapshot(path: Path = SNAPSHOT_PATH) -> dict[str, Any]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return json.load(handle)


class _Conn:
    def __init__(self, snapshot: dict[str, Any]) -> None:
        self.snapshot = snapshot
        self.rows: list[dict[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> "_Conn":
        if sql.strip().startswith("select id, name"):
            self.rows = [dict(r) for r in self.snapshot["directory"]]
        elif "with matched as" in sql:
            wanted = set(params[0])
            self.rows = [{"endpoint": e, **v} for e, v in self.snapshot["evidence"].items() if e in wanted]
        else:
            self.rows = []
        return self

    def fetchall(self) -> list[dict[str, Any]]:
        return self.rows


class _Catalogs:
    def __init__(self, snapshot: dict[str, Any]) -> None:
        self.snapshot = snapshot

    def cdp_search(self, query: str) -> Any:
        return self.snapshot["cdp"].get(query, {"resources": []})

    def mpp_catalog(self) -> Any:
        return self.snapshot["mpp"]


SEED = 20261117
_INDEXES: dict[tuple[int, int], Any] = {}

# Services that moved after the snapshot was taken, at their old address -> their address now, which is
# what cases.json names. The snapshot's results are read at today's address, so the committed snapshot
# and the current labels describe one directory.
# - Drip (2026-11-20): dripstack.xyz answers every request with a 308 to dripstack.com, and posts are
#   sold at /api/v2/x402/sources/... (w163; cases.json `about`).
MOVED = {
    "https://dripstack.xyz/api/v1/publications/{}/{}": "https://dripstack.com/api/v2/x402/sources/{sourceSlug}/{postSlug}",
}


def offline_index(snapshot: dict[str, Any], embedder: Any) -> Any:
    """The snapshot's offering index, built once per snapshot and model."""
    from crowdcode import offerings

    key = (id(snapshot), id(embedder))
    if key not in _INDEXES:
        data = snapshot["index"]
        ready = embedder is not None and getattr(embedder, "ready", lambda: False)()
        _INDEXES[key] = offerings.OfferingIndex(offerings.offerings_from_rows(data), embedder=embedder if ready else None,
                                                leaf_text=data.get("leaf_text"))
    return _INDEXES[key]


def offline_search(snapshot: dict[str, Any] | None = None, embedder: Any = "default", live: bool = False,
                   seed: int = SEED, **overrides: Any) -> Callable[[str], list[str]]:
    """``search(query) -> ranked endpoints`` over the snapshot.

    By default the index search (C13) with a fixed seed; ``live=True`` runs the
    live federated fallback over the snapshot's directory and catalogs.
    ``embedder=None`` ranks by keywords alone (the model unavailable);
    ``overrides`` patch discovery or offerings constants, for tuning experiments.
    """
    from crowdcode import discovery, offerings, semantic

    snapshot = snapshot or load_snapshot()
    if embedder == "default":
        semantic.EMBEDDER.warm(wait=True)
        embedder = semantic.EMBEDDER
    model = embedder if embedder is not None else _NoModel()
    networks = snapshot["networks"]
    index = None if live else offline_index(snapshot, embedder)

    @contextmanager
    def factory():
        yield _Conn(snapshot)

    def search(query: str) -> list[str]:
        patches = [mock.patch.object(offerings if hasattr(offerings, name) else discovery, name, value)
                   for name, value in overrides.items()]
        patches.append(mock.patch.object(discovery, "_service_networks", lambda conn: networks))
        for patch in patches:
            patch.start()
        try:
            if live:
                result = discovery.find_live(query, discovery.DEFAULT_NETWORKS, None, None, 10, factory,
                                             _Catalogs(snapshot), model)
            else:
                result = discovery.find_services(query, limit=10, index=index, embedder=model, seed=seed)
        finally:
            for patch in reversed(patches):
                patch.stop()
        return [MOVED.get(route_key(s["endpoint"]), s["endpoint"]) for s in result["services"]]

    return search


class _NoModel:
    """An embedder whose model never loads: keyword ranking only."""

    def similarities(self, query: str, documents: Any) -> None:
        return None

    def encode(self, texts: Any) -> None:
        return None

    def ready(self) -> bool:
        return False
