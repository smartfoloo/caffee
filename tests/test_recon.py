import requests

from caffee import recon

PORTAL_HTML = """<html><body>
<form id="agree" action="/wi2auth/agree"><input type="checkbox" name="agree" value="1"></form>
<script src="/js/app.bundle.js"></script>
</body></html>"""

BUNDLE_JS = """
var payload = {"login_method":"onetap","login_params":{"agree":"1"}};
fetch("/wi2auth/xhr/login", {method:"POST"});
var shin = "login_method":"lgovpre";
"""

META_REFRESH = (
    '<html><head><meta http-equiv="refresh" '
    'content="0;url=https://service.wi2.ne.jp/final"></head></html>'
)


class FakeResponse:
    def __init__(self, status, text, headers=None, url=""):
        self.status_code = status
        self.text = text
        self.headers = headers or {}
        self.url = url


def _install(monkeypatch, router):
    monkeypatch.setattr(
        requests.Session, "get", lambda self, url, **kw: router(url, **kw)
    )


def test_analyse_extracts_login_method_and_endpoint(monkeypatch):
    def router(url, **kw):
        if url.endswith("app.bundle.js"):
            return FakeResponse(200, BUNDLE_JS)
        if "hotspot" in url:
            return FakeResponse(
                302, "", {"Location": "https://service.wi2.ne.jp/portal"}, url
            )
        return FakeResponse(200, PORTAL_HTML, {}, url)

    _install(monkeypatch, router)
    data = recon.analyse("http://captive.apple.com/hotspot-detect.html", "Wi2premium")

    assert [h.status for h in data.hops] == [302, 200]
    assert data.login_methods == ["lgovpre", "onetap"]
    assert "/wi2auth/xhr/login" in data.auth_endpoints
    assert len(data.forms) == 1
    assert len(data.scripts) == 1


def test_follow_handles_meta_refresh_redirects(monkeypatch):
    """Some portals redirect via <meta refresh> rather than a 3xx."""
    seen = []

    def router(url, **kw):
        seen.append(url)
        if url.endswith("/final"):
            return FakeResponse(200, "<html>done</html>", {}, url)
        return FakeResponse(200, META_REFRESH, {}, url)

    _install(monkeypatch, router)
    hops = recon.follow("http://start/")

    assert seen[-1] == "https://service.wi2.ne.jp/final"
    assert len(hops) == 2


def test_follow_stops_on_unreachable_host(monkeypatch):
    def router(url, **kw):
        raise requests.ConnectionError("blocked")

    _install(monkeypatch, router)
    assert recon.follow("http://start/") == []


def test_follow_does_not_loop_forever(monkeypatch):
    def router(url, **kw):
        return FakeResponse(302, "", {"Location": "http://loop/"}, url)

    _install(monkeypatch, router)
    assert len(recon.follow("http://loop/")) == recon.MAX_HOPS


def test_verify_for_ip_literal_is_false():
    assert recon._verify_for("https://192.168.1.1/") is False
    assert recon._verify_for("http://10.0.0.1/portal") is False


def test_verify_for_hostname_is_true():
    assert recon._verify_for("https://service.wi2.ne.jp/portal") is True
    assert recon._verify_for("http://captive.apple.com/hotspot-detect.html") is True


def test_follow_disables_verification_for_ip_literal_url(monkeypatch):
    """A gateway probe's bare-IP portal URL must be fetchable, not SSL-rejected."""
    calls = []

    def router(url, **kw):
        calls.append(kw)
        return FakeResponse(200, "<html>done</html>", {}, url)

    _install(monkeypatch, router)
    recon.follow("https://192.168.1.1/")

    assert calls[0]["verify"] is False


def test_follow_verifies_for_hostname_url(monkeypatch):
    calls = []

    def router(url, **kw):
        calls.append(kw)
        return FakeResponse(200, "<html>done</html>", {}, url)

    _install(monkeypatch, router)
    recon.follow("https://service.wi2.ne.jp/portal")

    assert calls[0]["verify"] is True
