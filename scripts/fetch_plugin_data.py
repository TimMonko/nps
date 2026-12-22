"""Fetch every plugin's facts from plugin-api's v1 records (see nps.plugin_api).

No PyPI calls: each record lists every release with its upload time, and the
plugin's repository and Python support.

Outputs:
  data/plugin_releases.csv  one row per plugin
      (name, first_release, latest_release, n_versions, github_url, ...)
  data/plugin_versions.csv  one row per release (name, version, upload_time)
  data/github_repos.csv     one row per plugin (name, github_url)
  data/python_versions.csv  one row per plugin
      (name, first_release, requires_python, supported_versions, min_python, max_python)

``name`` is the PyPI spelling ("AlveolEye"); ``normalized_name`` the
record's name ("alveoleye").
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

from nps import plugin_api

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _normalize_ver(v: str) -> str:
    """Strip to major.minor: '3.11.0' -> '3.11', '3.10.*' -> '3.10'."""
    parts = v.split(".")
    return f"{parts[0]}.{parts[1]}"


def _ver_as_tuple(v: str) -> tuple[int, ...]:
    """Convert '3.10' -> (3, 10) for proper comparison. Handles patch versions too."""
    parts = v.split(".")
    return (int(parts[0]), int(parts[1]))


def parse_requires_python(req: str | None) -> tuple[str | None, str | None]:
    """Parse a requires_python string like '>=3.8' or '>=3.9,<3.13'.

    Returns (min_version, max_version) as strings like ('3.8', None) or ('3.9', '3.12').
    Both inclusive and normalized to major.minor.
    """
    if not req:
        return None, None
    min_ver: str | None = None
    max_ver: str | None = None
    for part in req.split(","):
        part = part.strip()
        try:
            if part.startswith(">="):
                ver = _normalize_ver(part[2:].strip())
                if min_ver is None or _ver_as_tuple(ver) > _ver_as_tuple(min_ver):
                    min_ver = ver
            elif part.startswith(">"):
                # >3.9 means 3.10+, convert to >=
                ver = _normalize_ver(part[1:].strip())
                t = _ver_as_tuple(ver)
                bumped = f"{t[0]}.{t[1] + 1}"
                if min_ver is None or _ver_as_tuple(bumped) > _ver_as_tuple(min_ver):
                    min_ver = bumped
            elif part.startswith("<="):
                ver = _normalize_ver(part[2:].strip())
                if max_ver is None or _ver_as_tuple(ver) < _ver_as_tuple(max_ver):
                    max_ver = ver
            elif part.startswith("<"):
                # <3.13 means <=3.12
                ver = _normalize_ver(part[1:].strip())
                t = _ver_as_tuple(ver)
                lowered = f"{t[0]}.{t[1] - 1}"
                if max_ver is None or _ver_as_tuple(lowered) < _ver_as_tuple(max_ver):
                    max_ver = lowered
            elif part.startswith("=="):
                ver = _normalize_ver(part[2:].strip())
                min_ver = ver
                max_ver = ver
        except (ValueError, IndexError):
            pass
    return min_ver, max_ver


def _utc(times: pd.Series) -> pd.Series:
    """ISO times as UTC datetimes, to the second (as PyPI's upload_time was)."""
    return pd.to_datetime(times, utc=True, format="ISO8601").dt.floor("s")


def plugin_tables(records: list[dict]) -> dict[str, pd.DataFrame]:
    """The four tables this script writes, from plugin-api records."""
    plugins, versions, pythons = [], [], []
    for record in records:
        name = plugin_api.pypi_name(record)
        releases = record.get("releases") or []
        versions.extend(
            {"name": name, "version": r["version"], "upload_time": r["uploaded"]}
            for r in releases
        )
        times = [r["uploaded"] for r in releases]
        plugins.append(
            {
                "name": name,
                "normalized_name": record["name"],
                "first_release": min(times, default=None),
                "latest_release": max(times, default=None),
                "n_versions": len(releases),
                "pypi_versions": len(record.get("pypi_versions") or []),
                "conda_versions": len(record.get("conda_versions") or []),
                "github_url": plugin_api.github_url(record),
                "summary": record.get("summary", ""),
                "author": ", ".join(record.get("authors") or []) or None,
                "license": record.get("license"),
            }
        )
        min_py, max_py = parse_requires_python(record.get("requires_python"))
        pythons.append(
            {
                "name": name,
                "requires_python": record.get("requires_python"),
                # sorted as text, as before ("3.10,3.11,3.9")
                "supported_versions": ",".join(sorted(record.get("python_versions") or [])),
                # "v" prefix so pandas doesn't read 3.10 as the float 3.1
                "min_python": f"v{min_py}" if min_py else None,
                "max_python": f"v{max_py}" if max_py else None,
            }
        )

    releases = pd.DataFrame(plugins).sort_values("name", key=lambda s: s.str.lower())
    for column in ("first_release", "latest_release"):
        releases[column] = _utc(releases[column])
    table = pd.DataFrame(versions, columns=["name", "version", "upload_time"])
    table["upload_time"] = _utc(table["upload_time"])
    python = pd.DataFrame(pythons).merge(releases[["name", "first_release"]], on="name")
    columns = ["name", "first_release", "requires_python", "supported_versions", "min_python", "max_python"]
    return {
        "plugin_releases.csv": releases,
        "plugin_versions.csv": table.sort_values(["name", "upload_time"]),
        "github_repos.csv": releases[["name", "github_url"]],
        "python_versions.csv": python[columns].sort_values("name", key=lambda s: s.str.lower()),
    }


def main() -> int:
    print(f"=== Phase 1.2: Fetching plugin records from {plugin_api.base()} ===", file=sys.stderr, flush=True)
    records = plugin_api.records(refresh=True)
    print(f"  {len(records)} plugins", file=sys.stderr, flush=True)

    for file_name, df in plugin_tables(records).items():
        df.to_csv(DATA_DIR / file_name, index=False)
        print(f"  Saved {len(df)} rows to data/{file_name}", file=sys.stderr)

    releases = pd.read_csv(DATA_DIR / "plugin_releases.csv")
    print(f"  {releases['github_url'].notna().sum()} plugins with a GitHub repository", file=sys.stderr)
    first = pd.to_datetime(releases["first_release"], utc=True)
    print(f"  First releases from {first.min().date()} to {first.max().date()}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
