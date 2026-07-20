import pytest
import requests

from caffee import connectivity
from caffee.connectivity import Endpoint, Status


class FakeResponse:
    def __init__(self, status, text="", headers=None, url="http://x/"):
        self.status_code = status
        self.text = text
        self.content = text.encode()
        self.headers = headers or {}
        self.url = url


def responder(mapping, monkeypatch):
    """mapping: url -> FakeResponse or an exception instance to raise."""

    def get(url, **kwargs):
        outcome = mapping[url]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(requests, "get", get)


APPLE = connectivity.ENDPOINTS[0]


def test_online(monkeypatch):
    responder(
        {e.url: FakeResponse(e.expect_status, e.expect_body or "") for e in connectivity.ENDPOINTS},
        monkeypatch,
    )
    assert connectivity.probe().status is Status.ONLINE


def test_portal_interstitial_returning_200_is_not_online(monkeypatch):
    """The wicafe bug: a portal answering 200 with its own page read as online."""
    responder(
        {e.url: FakeResponse(200, "<html>Wi2 login please agree</html>") for e in connectivity.ENDPOINTS},
        monkeypatch,
    )
    result = connectivity.probe()
    assert result.status is Status.PORTAL


def test_portal_redirect(monkeypatch):
    responder(
        {
            e.url: FakeResponse(302, "", {"Location": "https://service.wi2.ne.jp/x"})
            for e in connectivity.ENDPOINTS
        },
        monkeypatch,
    )
    result = connectivity.probe()
    assert result.status is Status.PORTAL
    assert result.portal_url == "https://service.wi2.ne.jp/x"


def test_one_dead_endpoint_still_online(monkeypatch):
    """A single blocked or slow domain must not look like an outage."""
    mapping = {e.url: FakeResponse(e.expect_status, e.expect_body or "") for e in connectivity.ENDPOINTS}
    mapping[APPLE.url] = requests.ConnectTimeout("blocked")
    responder(mapping, monkeypatch)
    assert connectivity.probe().status is Status.ONLINE


DNS_ERROR = requests.ConnectionError(
    "Failed to resolve 'captive.apple.com' ([Errno 8] nodename nor servname "
    "provided, or not known)"
)


def _all_endpoints(outcome):
    return {e.url: outcome for e in connectivity.ENDPOINTS}


@pytest.fixture(autouse=True)
def no_gateway(monkeypatch):
    """Default to 'no gateway' so tests exercise the public-IP path.

    Individual tests override this to test gateway detection.
    """
    from caffee import netinfo

    monkeypatch.setattr(netinfo, "default_gateway", lambda: None)


def test_offline_when_everything_fails(monkeypatch):
    mapping = _all_endpoints(requests.ConnectionError("no route"))
    mapping.update({url: requests.ConnectionError("no route") for url in connectivity.IP_ENDPOINTS})
    responder(mapping, monkeypatch)
    assert connectivity.probe().status is Status.OFFLINE


def test_dns_blocked_portal_is_not_offline(monkeypatch):
    """Wi2 blocks DNS pre-auth. Every hostname fails, but a portal is there.

    Regression for the real-world failure: this reported OFFLINE and told the
    user their wifi was not associated.
    """
    mapping = _all_endpoints(DNS_ERROR)
    mapping.update(
        {
            url: FakeResponse(
                302, "", {"Location": "https://service.wi2.ne.jp/wi2auth/"}, url
            )
            for url in connectivity.IP_ENDPOINTS
        }
    )
    responder(mapping, monkeypatch)

    result = connectivity.probe()
    assert result.status is Status.PORTAL
    assert result.portal_url == "https://service.wi2.ne.jp/wi2auth/"
    assert "DNS blocked" in result.detail


def test_dns_blocked_portal_detected_by_body(monkeypatch):
    """Some portals answer the raw IP with their page instead of a redirect."""
    mapping = _all_endpoints(DNS_ERROR)
    mapping.update(
        {
            url: FakeResponse(200, "<html>Wi2 ご利用規約に同意</html>", {}, url)
            for url in connectivity.IP_ENDPOINTS
        }
    )
    responder(mapping, monkeypatch)
    assert connectivity.probe().status is Status.PORTAL


def test_dns_broken_but_upstream_reachable_is_offline(monkeypatch):
    """1.1.1.1 redirecting to itself means no portal — just broken DNS."""
    mapping = _all_endpoints(DNS_ERROR)
    mapping.update(
        {
            url: FakeResponse(301, "", {"Location": "https://1.1.1.1/"}, url)
            for url in connectivity.IP_ENDPOINTS
        }
    )
    responder(mapping, monkeypatch)

    result = connectivity.probe()
    assert result.status is Status.OFFLINE
    assert "DNS" in result.detail


def test_generate_204_requires_empty_body(monkeypatch):
    gstatic = connectivity.ENDPOINTS[1]
    assert gstatic.matches(FakeResponse(204, ""))
    assert not gstatic.matches(FakeResponse(204, "<html>portal</html>"))


def test_gateway_portal_is_detected_when_public_ips_are_blackholed(monkeypatch):
    """The real Wi2 case: DNS dead, public IPs unroutable, portal on the gateway.

    Probing only public IPs reported OFFLINE and missed the portal entirely.
    """
    from caffee import netinfo

    monkeypatch.setattr(netinfo, "default_gateway", lambda: "192.168.1.1")

    mapping = _all_endpoints(DNS_ERROR)
    mapping.update({url: requests.ConnectTimeout("blackholed") for url in connectivity.IP_ENDPOINTS})
    mapping["http://192.168.1.1/"] = FakeResponse(
        302, "", {"Location": "https://portal.wi2.ne.jp/login"}, "http://192.168.1.1/"
    )
    responder(mapping, monkeypatch)

    result = connectivity.probe()
    assert result.status is Status.PORTAL
    assert result.portal_url == "https://portal.wi2.ne.jp/login"


def test_gateway_answering_http_is_worth_reporting(monkeypatch):
    """Even a bare 200 from the gateway beats reporting 'offline'."""
    from caffee import netinfo

    monkeypatch.setattr(netinfo, "default_gateway", lambda: "10.0.0.1")

    mapping = _all_endpoints(DNS_ERROR)
    mapping.update({url: requests.ConnectTimeout("blackholed") for url in connectivity.IP_ENDPOINTS})
    mapping["http://10.0.0.1/"] = FakeResponse(200, "<html>router</html>", {}, "http://10.0.0.1/")
    responder(mapping, monkeypatch)

    result = connectivity.probe()
    assert result.status is Status.PORTAL
    assert "10.0.0.1" in result.detail


def test_portal_found_before_transport_failures_is_not_discarded(monkeypatch):
    """A portal seen on one endpoint must survive later transport failures.

    Regression: transport_failures >= 2 used to unconditionally fall through
    to _probe_by_ip(), discarding portal evidence already gathered.
    """
    monkeypatch.setattr(connectivity.random, "shuffle", lambda seq: None)

    apple, gstatic, neverssl = connectivity.ENDPOINTS
    mapping = {
        apple.url: FakeResponse(302, "", {"Location": "https://service.wi2.ne.jp/x"}),
        gstatic.url: requests.ConnectTimeout("blocked"),
        neverssl.url: requests.ConnectTimeout("blocked"),
    }
    responder(mapping, monkeypatch)

    result = connectivity.probe()
    assert result.status is Status.PORTAL
    assert result.portal_url == "https://service.wi2.ne.jp/x"


def test_unreachable_gateway_falls_through_to_public_ips(monkeypatch):
    from caffee import netinfo

    monkeypatch.setattr(netinfo, "default_gateway", lambda: "10.0.0.1")

    mapping = _all_endpoints(DNS_ERROR)
    mapping["http://10.0.0.1/"] = requests.ConnectTimeout("no answer")
    mapping["https://10.0.0.1/"] = requests.ConnectTimeout("no answer")
    mapping.update(
        {url: FakeResponse(301, "", {"Location": "https://1.1.1.1/"}, url) for url in connectivity.IP_ENDPOINTS}
    )
    responder(mapping, monkeypatch)

    assert connectivity.probe().status is Status.OFFLINE
