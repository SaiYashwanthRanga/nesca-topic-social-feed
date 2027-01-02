import re

from fastapi.testclient import TestClient

from app import main


def test_browsers_always_get_the_current_version(monkeypatch, tmp_path):
    web = TestClient(main.app)
    page = web.get("/")
    assert page.headers["cache-control"] == "no-cache"
    links = re.findall(r'"(/static/[\w.-]+\.(?:js|css)\?v=\w{10})"', page.text)
    assert len(links) >= 2
    for link in links:
        file = web.get(link)
        assert file.status_code == 200 and file.headers["cache-control"] == "no-cache"
        assert web.get(link, headers={"If-None-Match": file.headers["etag"]}).status_code == 304

    (tmp_path / "index.html").write_text('<script src="/static/app.js"></script>')
    monkeypatch.setattr(main, "STATIC", tmp_path)
    versions = set()
    for code in ("old", "new"):
        (tmp_path / "app.js").write_text(code)
        versions.add(web.get("/").text)
    assert len(versions) == 2
