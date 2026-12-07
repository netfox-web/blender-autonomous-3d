"""Shared admin shell and feature directory: every page reachable, every route catalogued."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fox3d.api import create_app
from fox3d.features import FEATURES, GROUPS, feature_index
from fox3d.product_dna import FAMILY_ID

STATIC = Path(__file__).resolve().parents[1] / "src" / "fox3d" / "static"
PAGES = [f for f in FEATURES if f["kind"] == "page"]


@pytest.fixture()
def client(platform):  # noqa: ANN001 - conftest fixture
    return TestClient(create_app(platform))


def test_every_route_belongs_to_a_feature(client: TestClient) -> None:
    index = client.get("/api/admin/features").json()
    assert index["unclaimed"] == [], "new route has no entry in fox3d/features.py"
    live = [f for f in index["features"] if f["kind"] != "blocked"]
    assert len(live) == 24
    missing = [f["id"] for f in live if not f["routes"]]
    assert missing == []
    assert sum(len(f["routes"]) for f in live) >= 280
    for feature_id in ("scenes", "recipes", "models", "golden", "print", "portfolio", "pilot-shipping", "releases", "prototypes"):
        feature = next(f for f in index["features"] if f["id"] == feature_id)
        assert feature["routes"], feature_id
    jobs = next(f for f in index["features"] if f["id"] == "jobs")
    listing = next(r for r in jobs["routes"] if r["path"] == "/api/3d/jobs")
    assert "GET" in listing["methods"].split(",")
    assert "POST" in listing["methods"].split(",")
    assert "HEAD" not in listing["methods"].split(",")


def test_registry_is_consistent() -> None:
    ids = [f["id"] for f in FEATURES]
    assert len(ids) == len(set(ids))
    groups = {g["id"] for g in GROUPS}
    for f in FEATURES:
        assert f["group"] in groups and f["kind"] in {"page", "api", "blocked"}
        assert f["title"] and f["summary"]
        assert bool(f.get("href")) == (f["kind"] == "page")
        if f["kind"] == "blocked":
            assert f.get("waitingFor")
        else:
            assert f.get("prefixes")


@pytest.mark.parametrize("feature", PAGES, ids=[f["id"] for f in PAGES])
def test_every_page_loads_the_shared_shell(client: TestClient, feature: dict) -> None:
    res = client.get(feature["href"])
    assert res.status_code == 200
    assert "/admin/recipes/assets/fox3d-shell.js" in res.text
    assert "/admin/recipes/assets/fox3d-shell.css" in res.text
    # the old per-page navs are gone, the sidebar is the only navigation
    assert 'aria-label="工作台導覽"' not in res.text
    assert 'class="workbench-nav"' not in res.text


@pytest.mark.parametrize("name", ["fox3d-shell.js", "fox3d-shell.css", "features.js", "features.css"])
def test_shell_assets_are_served(client: TestClient, name: str) -> None:
    res = client.get(f"/admin/recipes/assets/{name}")
    assert res.status_code == 200 and res.content


def test_feature_index_longest_prefix_wins() -> None:
    class R:
        def __init__(self, path: str) -> None:
            self.path, self.methods = path, {"GET"}

    index = feature_index([R("/api/recipe-library/golden/x"), R("/api/recipe-library/products"), R("/admin"), R("/nowhere")])
    owner = {r["path"]: f["id"] for f in index["features"] for r in f["routes"]}
    assert owner["/api/recipe-library/golden/x"] == "golden"
    assert owner["/api/recipe-library/products"] == "recipes"
    assert owner["/admin"] == "control"
    assert index["unclaimed"] == [{"path": "/nowhere", "methods": "GET"}]


def test_included_router_paths_merge_methods_and_unclaimed_children_are_caught() -> None:
    class Leaf:
        def __init__(self, path: str, methods: set[str]) -> None:
            self.path = path
            self.methods = set(methods)

    class ByContexts:
        def __init__(self, children: list[Leaf]) -> None:
            self.path = None
            self._children = children

        def effective_route_contexts(self) -> list[Leaf]:
            return list(self._children)

    class ByRoutes:
        def __init__(self, children: list[object]) -> None:
            self.path = None
            self.routes = children

    nested = ByRoutes(
        [
            Leaf("/api/not-a-real-feature", {"GET", "HEAD"}),
            Leaf("/api/portfolio/from-child", {"PUT"}),
            Leaf("/admin/recipes/assets/app.js", {"GET"}),
            Leaf("/", {"GET"}),
        ]
    )
    included = ByContexts(
        [
            Leaf("/api/portfolio/from-child", {"POST", "HEAD"}),
            Leaf("/api/ecommerce-scenes/from-include", {"GET"}),
            Leaf("/only-head", {"HEAD"}),
        ]
    )
    index = feature_index([nested, included, Leaf("/api/3d/jobs", {"GET"}), Leaf("/api/3d/jobs", {"POST", "HEAD"})])
    owner = {r["path"]: (f["id"], r["methods"]) for f in index["features"] for r in f["routes"]}
    assert owner["/api/portfolio/from-child"] == ("portfolio", "POST,PUT")
    assert owner["/api/ecommerce-scenes/from-include"] == ("scenes", "GET")
    assert owner["/api/3d/jobs"] == ("jobs", "GET,POST")
    assert "/admin/recipes/assets/app.js" not in owner
    assert "/only-head" not in owner
    assert "/" not in owner
    assert index["unclaimed"] == [{"path": "/api/not-a-real-feature", "methods": "GET"}]


def test_golden_page_asks_for_the_real_dna_family() -> None:
    # The DNA panel always failed: the page sent a family id the API 404s on.
    assert f"familyId='{FAMILY_ID}'" in (STATIC / "golden-product.js").read_text(encoding="utf-8")


def test_print_page_has_no_missing_script() -> None:
    assert "three.min.js" not in (STATIC / "print-workspace.html").read_text(encoding="utf-8")


def test_print_workspace_js_uses_ids_from_html() -> None:
    """print-workspace.js must bind to ids that exist in print-workspace.html (regression for #40)."""
    import re

    html = (STATIC / "print-workspace.html").read_text(encoding="utf-8")
    html_ids = {m.group(1) for m in re.finditer(r'\bid="([^"]+)"', html)}
    runtime_only = {"source-more", "pf-more"}
    for name in ("print-workspace.js", "printfox-bridge.js"):
        js = (STATIC / name).read_text(encoding="utf-8")
        bound = {m.group(1) for m in re.finditer(r"""\$\(['"]([a-zA-Z0-9_-]+)['"]\)""", js)}
        missing = sorted(bound - html_ids - runtime_only)
        assert not missing, f"{name} references missing element ids: {missing}"


def test_plugin_page_assets_are_confined(client: TestClient) -> None:
    for bad in ["../features.py", "x.html", "..%2Ffox3d-shell.js", "missing.js"]:
        assert client.get(f"/admin/pages/assets/{bad}").status_code == 404


def test_plugin_page_claims_turn_api_groups_into_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    import fox3d.admin_pages as pages
    from fox3d.features import resolved_features

    monkeypatch.setattr(pages, "page_features", lambda: {"factory": "/admin/factory"})
    factory = next(f for f in resolved_features() if f["id"] == "factory")
    assert factory["kind"] == "page" and factory["href"] == "/admin/factory"
    assert "/admin/factory" in factory["prefixes"] and "/api/pages/factory" in factory["prefixes"]
    monkeypatch.setattr(pages, "page_features", lambda: {"no-such-feature": "/admin/x"})
    with pytest.raises(ValueError):
        resolved_features()


def test_shell_keeps_hidden_attribute_authoritative() -> None:
    # page CSS like `.panel{display:flex}` must not reveal elements marked hidden
    assert "[hidden]{display:none!important}" in (STATIC / "fox3d-shell.css").read_text(encoding="utf-8")
