"""The fetch scripts' use of plugin-api records, on a small local base."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from nps import plugin_api

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import detect_plugin_template_usage
import fetch_conda_forge
import fetch_plugin_data

RECORD = {
    "name": "napari-foo",
    "pypi_name": "Napari_Foo",
    "metadata": {"name": "napari_foo"},  # a wheel's own spelling: not used
    "summary": "Foo for napari",
    "authors": ["Ada Lovelace", "Bob B"],
    "license": "MIT",
    "links": [
        {"label": "PyPI", "url": "https://pypi.org/project/napari-foo/", "kind": "pypi"},
        {"label": "ada/tools/napari-foo", "url": "https://github.com/ada/tools/tree/main/napari-foo", "kind": "github"},
    ],
    "requires_python": ">=3.10, <3.13",
    "python_versions": ["3.10", "3.11", "3.12"],
    "pypi_versions": ["1.1", "1.0"],
    "conda_versions": ["1.0"],
    "conda_name": "conda-forge/napari-foo",
    "conda_feedstock": "napari-foo-feedstock",
    "conda_maintainers": ["bob", "Ada"],
    "conda_teams": ["conda-forge/napari"],
    "releases": [
        {"version": "1.2rc1", "uploaded": "2026-06-01T00:00:00Z", "yanked": False, "napari": True},
        {"version": "1.1", "uploaded": "2026-05-06T07:08:09.500Z", "yanked": False, "napari": True},
        {"version": "1.0", "uploaded": "2024-01-02T03:04:05Z", "yanked": False, "napari": True},
    ],
    "conda_releases": [{"version": "1.0", "uploaded": "2024-01-31T09:00:00Z"}],
    "readme_html": "<p>Foo</p>",
}


@pytest.fixture
def base(tmp_path, monkeypatch):
    (tmp_path / "plugins").mkdir()
    (tmp_path / "plugins.json").write_text(json.dumps([{"name": "napari-foo"}]))
    (tmp_path / "plugins" / "napari-foo.json").write_text(json.dumps(RECORD))
    monkeypatch.setenv("NPS_PLUGIN_API", str(tmp_path))
    monkeypatch.setattr(plugin_api, "CACHE", tmp_path / "cache" / "records.json")
    return tmp_path


def test_records_from_a_local_base_are_cached(base):
    assert plugin_api.records() == [RECORD]
    (base / "plugins" / "napari-foo.json").unlink()
    assert plugin_api.records() == [RECORD]  # from the cache


def test_names_and_repository():
    assert plugin_api.pypi_name(RECORD) == "Napari_Foo"
    assert plugin_api.pypi_name({"name": "x"}) == "x"
    assert plugin_api.github_url(RECORD) == "https://github.com/ada/tools"  # the monorepo
    assert plugin_api.github_url({"links": []}) is None


def test_plugin_tables():
    tables = fetch_plugin_data.plugin_tables([RECORD])
    releases = tables["plugin_releases.csv"].iloc[0]
    assert releases["name"] == "Napari_Foo"
    assert releases["normalized_name"] == "napari-foo"
    assert str(releases["first_release"]) == "2024-01-02 03:04:05+00:00"
    assert str(releases["latest_release"]) == "2026-06-01 00:00:00+00:00"
    assert releases["n_versions"] == 3
    assert releases["author"] == "Ada Lovelace, Bob B"
    versions = tables["plugin_versions.csv"]
    assert list(versions["version"]) == ["1.0", "1.1", "1.2rc1"]  # oldest first
    assert str(versions["upload_time"].iloc[1]) == "2026-05-06 07:08:09+00:00"  # to the second
    python = tables["python_versions.csv"].iloc[0]
    assert (python["min_python"], python["max_python"]) == ("v3.10", "v3.12")
    assert python["supported_versions"] == "3.10,3.11,3.12"


def test_conda_forge_row_from_the_record():
    row = fetch_conda_forge.plugin_row(RECORD, outputs={}, submitters={"napari-foo-feedstock": "ada"})
    assert row["pypi_version"] == "1.1"  # newest stable, not the release candidate
    assert row["feedstock"] == "napari-foo-feedstock"
    assert (row["conda_version"], row["conda_first_release"]) == ("1.0", "2024-01-31")
    assert (row["releases_behind"], row["behind_since"]) == (1, "2026-05-06")
    assert (row["maintainers"], row["teams"]) == ("Ada bob", "conda-forge/napari")
    assert row["submitted_by"] == "ada"


@pytest.mark.parametrize(
    ("record", "era"),
    [
        # the template hides this sentence in a comment: only the raw README has it
        ({"readme": "<!-- generated with [Cookiecutter] ... [cookiecutter-napari-plugin] -->"}, "cookiecutter"),
        ({"readme_html": "<p>generated with <a href='https://copier.readthedocs.io'>copier</a> "
          "using the <a href='https://github.com/napari/napari-plugin-template'>template</a></p>"}, "copier"),
        ({"readme_html": "<img src='https://img.shields.io/endpoint?url=https://api.napari-hub.org/shields/x'>"
          "<a href='https://codecov.io/gh/ada/x'>codecov</a>"}, "template"),
        ({"readme_html": "<p>Try the napari plugin template</p>"}, None),
    ],
)
def test_template_markers_in_the_readme(record, era):
    hit = detect_plugin_template_usage.check_readme(record)
    assert (hit or (None,))[0] == era
