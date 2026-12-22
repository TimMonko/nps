"""Read napari plugin facts from plugin-api, nps's one source for plugins.

plugin-api (https://github.com/napari/plugin-api) publishes a record per
plugin under ``/api/v1/``: names, links, Python support, every PyPI and
conda-forge release with its upload time, the conda-forge feedstock and its
maintainers. nps reads those records instead of PyPI, anaconda.org or
npe2api's raw files. The record's fields are described in its schema,
``<base>/schema.json``.

The base is ``$NPS_PLUGIN_API``: a URL, or a local folder holding
``plugins.json`` and ``plugins/`` (e.g. a site built by plugin-api's
``scripts/build_site.py``). By default it is plugin-api's daily deploy on
TimMonko's fork, built from its own fetch; switch to
``https://api.napari.org/api/v1`` once that serves v1.

``records()`` fetches every record once per day and keeps them in
``.cache/plugin-api/`` (gitignored), so the fetch scripts share one download.
"""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests

DEFAULT_BASE = "https://npe2api.npe2api-worker.workers.dev/api/v1"
CACHE = Path(__file__).resolve().parents[2] / ".cache" / "plugin-api" / "records.json"
CACHE_HOURS = 24
# Cloudflare turns away clients that send no recognisable User-Agent.
HEADERS = {"User-Agent": "nps (https://github.com/TimMonko/nps)"}


def base() -> str:
    return os.environ.get("NPS_PLUGIN_API", DEFAULT_BASE).rstrip("/")


def _get(rel: str, session: requests.Session | None = None) -> Any:
    root = base()
    if not root.startswith(("http://", "https://")):
        return json.loads((Path(root) / rel).read_text(encoding="utf-8"))
    for attempt in range(4):
        try:
            resp = (session or requests).get(f"{root}/{rel}", headers=HEADERS, timeout=30)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def cards() -> list[dict]:
    """One card per plugin (plugins.json): the short form of each record."""
    return _get("plugins.json")


def records(refresh: bool = False) -> list[dict]:
    """The full record of every plugin, sorted by normalized name.

    Read from the cache if it is under a day old and from the same base,
    unless ``refresh``.
    """
    if not refresh and CACHE.exists():
        cached = json.loads(CACHE.read_text(encoding="utf-8"))
        fresh = time.time() - cached["fetched"] < CACHE_HOURS * 3600
        if fresh and cached["base"] == base():
            return cached["records"]
    names = [card["name"] for card in cards()]
    with requests.Session() as session, ThreadPoolExecutor(16) as pool:
        found = list(pool.map(lambda n: _get(f"plugins/{n}.json", session), names))
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(
        json.dumps({"base": base(), "fetched": time.time(), "records": found}),
        encoding="utf-8",
    )
    return found


def pypi_name(record: dict) -> str:
    """The name as PyPI spells it ("AlveolEye", "micro-sam"); nps's tables
    are keyed on it. The record's ``name`` is the normalized form."""
    return record.get("pypi_name") or record["name"]


def github_url(record: dict) -> str | None:
    """``https://github.com/<owner>/<repo>`` of the plugin's repository, if it
    is on GitHub. A monorepo package's link points into a folder; this is
    the repository it is in."""
    for link in record.get("links") or []:
        if link["kind"] == "github":
            owner, repo = link["url"].removeprefix("https://github.com/").split("/")[:2]
            return f"https://github.com/{owner}/{repo}"
    return None
