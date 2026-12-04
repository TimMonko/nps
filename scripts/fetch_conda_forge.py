"""Fetch which plugins are on conda-forge, how current they are and who maintains them.

Compares every plugin listed on npe2api with its conda-forge package: versions
and upload times from PyPI and anaconda.org, maintainers from the recipe as
parsed by the conda-forge bot, and who submitted the recipe from the
staged-recipes history (needs `gh` auth, only for feedstocks not in the last CSV).

Output: data/plugin_conda_forge.csv, one row per plugin
    name, first_release, pypi_version, pypi_release  (newest stable, non-yanked)
    feedstock, conda_version, conda_first_release    (empty if not on conda-forge)
    releases_behind, behind_since   (stable PyPI releases newer than conda_version,
                                     and the date of the first of them)
    maintainers, teams              (space-separated, from the recipe)
    submitted_by                    (GitHub login that added the recipe to conda-forge)
    as_of                           (the day of the fetch)
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import requests
from packaging.version import InvalidVersion, Version

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

RAW = "https://raw.githubusercontent.com"
NPE2API = f"{RAW}/napari/npe2api/main/public"
FEEDSTOCK_OUTPUTS = f"{RAW}/conda-forge/feedstock-outputs/single-file/feedstock-outputs.json"
BOT_RECIPES = f"{RAW}/conda-forge/conda-forge-bot-data-node_attrs/main"


def _get(url: str) -> dict | list:
    for attempt in range(3):
        try:
            resp = requests.get(url, timeout=60)
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException:
            if attempt == 2:
                raise
    raise AssertionError("unreachable")


def _version(text: str) -> Version | None:
    try:
        return Version(text)
    except InvalidVersion:
        return None


def pypi_releases(name: str) -> dict[Version, dict]:
    """Every release of ``name``: its first upload time and whether it is yanked."""
    releases = _get(f"https://pypi.org/pypi/{name}/json")["releases"]
    return {
        version: {
            "time": min(f["upload_time_iso_8601"] for f in files),
            "yanked": all(f["yanked"] for f in files),
        }
        for text, files in releases.items()
        if files and (version := _version(text))
    }


def stable_releases(releases: dict[Version, dict]) -> dict[Version, str]:
    """Upload times of the stable releases, or of all of them if none is stable."""
    kept = {v: r["time"] for v, r in releases.items() if not r["yanked"]}
    kept = kept or {v: r["time"] for v, r in releases.items()}
    return {v: t for v, t in kept.items() if not v.is_prerelease} or kept


def conda_releases(info: dict) -> dict[Version, str]:
    """Upload times of the versions that can be installed from conda-forge."""
    times: dict[Version, str] = {}
    for file in info["files"]:
        version = _version(file["version"])
        # `files` can also have files that are not in the channel; `versions` doesn't
        if version and file["version"] in info["versions"] and "broken" not in file["labels"]:
            times[version] = min(times.get(version, file["upload_time"]), file["upload_time"])
    return times


def recipe_maintainers(feedstock: str) -> list[str]:
    """The maintainers in the feedstock's recipe; teams look like ``conda-forge/napari``."""
    file_name = f"{feedstock}.json"
    shard = "/".join(hashlib.sha1(file_name.encode()).hexdigest()[:5])
    return _get(f"{BOT_RECIPES}/{shard}/{file_name}")["meta_yaml"]["extra"]["recipe-maintainers"]


def _gh(path: str) -> list:
    result = subprocess.run(["gh", "api", path], capture_output=True, check=True)
    return json.loads(result.stdout)


def recipe_submitter(feedstock: str, plugin: str) -> str | None:
    """The author of the staged-recipes pull request that added the recipe."""
    staged = "repos/conda-forge/staged-recipes/commits"
    for folder in dict.fromkeys([feedstock, plugin]):  # folders keep the case they were added with
        commits = _gh(f"{staged}?path=recipes/{folder}&per_page=100")
        for commit in reversed(commits):  # oldest first
            for pull in _gh(f"{staged}/{commit['sha']}/pulls"):
                if pull["merged_at"]:
                    return pull["user"]["login"]
        if commits:  # merged without a pull request that GitHub knows of
            return (commits[-1]["author"] or {}).get("login")
    return None


def plugin_row(
    name: str, conda_name: str | None, outputs: dict[str, list[str]], submitters: dict[str, str]
) -> dict:
    releases = pypi_releases(name)
    stable = stable_releases(releases)
    newest = max(stable)
    row = {
        "name": name,
        "first_release": min(r["time"] for r in releases.values())[:10],
        "pypi_version": str(newest),
        "pypi_release": stable[newest][:10],
    }
    if conda_name is None:
        return row
    feedstock = outputs[conda_name.split("/")[-1]][0]
    conda = conda_releases(_get(f"https://api.anaconda.org/package/{conda_name}"))
    missed = [t for v, t in stable.items() if v > max(conda)]
    listed = sorted(recipe_maintainers(feedstock), key=str.lower)
    return row | {
        "feedstock": feedstock,
        "conda_version": str(max(conda)),
        "conda_first_release": min(conda.values())[:10],
        "releases_behind": len(missed),
        "behind_since": min(missed)[:10] if missed else None,
        "maintainers": " ".join(m for m in listed if "/" not in m),
        "teams": " ".join(m for m in listed if "/" in m),
        "submitted_by": submitters.get(feedstock) or recipe_submitter(feedstock, name),
    }


def main() -> int:
    print("=== Fetching conda-forge status of plugins ===", file=sys.stderr, flush=True)
    names = [p["name"] for p in _get(f"{NPE2API}/extended_summary.json")]
    conda_map = _get(f"{NPE2API}/conda.json")  # normalized name -> conda-forge/<package>
    outputs = _get(FEEDSTOCK_OUTPUTS)
    path = DATA_DIR / "plugin_conda_forge.csv"
    submitters = {}  # these never change, so look up only new feedstocks
    if path.exists():
        last = pd.read_csv(path).dropna(subset=["submitted_by"])
        submitters = dict(zip(last["feedstock"], last["submitted_by"]))

    def fetch(name: str) -> dict:
        normalized = name.lower().replace("_", "-").replace(".", "-")
        return plugin_row(name, conda_map.get(normalized), outputs, submitters)

    # any failure stops here, so a partial fetch never replaces good data
    with ThreadPoolExecutor(12) as pool:
        df = pd.DataFrame(pool.map(fetch, names))
    df["releases_behind"] = df["releases_behind"].astype("Int64")
    df["as_of"] = f"{pd.Timestamp.now(tz='UTC'):%Y-%m-%d}"
    df.sort_values("name", key=lambda s: s.str.lower()).to_csv(path, index=False)
    print(f"Saved {len(df)} plugins, {df['feedstock'].notna().sum()} on conda-forge, to {path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
