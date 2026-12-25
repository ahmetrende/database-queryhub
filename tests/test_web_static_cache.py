"""Cache-Control on static files.

`/brand/` holds logos that keep their file names when they change (for
example the dark-theme AWS logo). Without a Cache-Control header a browser
guesses a cache lifetime from Last-Modified and can show an old logo for
days. These files must revalidate on every use: `no-cache` plus the ETag
that StaticFiles already sends gives a cheap 304 when nothing changed.

`index.html` stays `no-store`. Content-hashed bundles under `/assets/` are
left alone so the browser can cache them.
"""
import logging

import pytest
from starlette.testclient import TestClient

from queryhub import db
from queryhub.web import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    logging.disable(logging.CRITICAL)
    monkeypatch.setattr(db, "init_pool", lambda: None)
    from queryhub.slack_app import notifications
    monkeypatch.setattr(notifications, "announce_restart", lambda *a, **k: None)

    (tmp_path / "index.html").write_text(
        "<html><head><title>t</title></head><body></body></html>",
        encoding="utf-8")
    (tmp_path / "brand" / "providers").mkdir(parents=True)
    (tmp_path / "brand" / "providers" / "aws-dark.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "index-abc123.js").write_text(
        "console.log(1)", encoding="utf-8")
    monkeypatch.setenv("QH_WEB_STATIC_DIR", str(tmp_path))
    with TestClient(app.create_app()) as c:
        yield c


def test_brand_files_must_revalidate(client):
    r = client.get("/brand/providers/aws-dark.svg")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"


def test_brand_files_still_answer_a_conditional_request_with_304(client):
    first = client.get("/brand/providers/aws-dark.svg")
    r = client.get("/brand/providers/aws-dark.svg",
                   headers={"If-None-Match": first.headers["etag"]})
    assert r.status_code == 304
    assert r.headers["cache-control"] == "no-cache"


def test_hashed_assets_are_not_changed(client):
    r = client.get("/assets/index-abc123.js")
    assert r.status_code == 200
    assert "cache-control" not in r.headers


def test_index_html_stays_no_store(client):
    r = client.get("/")
    assert r.headers["cache-control"] == "no-store"


def test_missing_brand_file_is_still_404(client):
    assert client.get("/brand/nope.svg").status_code == 404
