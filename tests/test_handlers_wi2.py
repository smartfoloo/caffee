import json

import pytest
import requests

from caffee.errors import NetworkBlip, PortalChanged
from caffee.handlers import candidates, registry
from caffee.handlers.base import PortalContext, check_wi2_result
from caffee.handlers.wi2 import Wi2Generic, Wi2OneTap

# Verbatim from Veloce's login-min.js
# (service.wi2.ne.jp/freewifi/veloce-wifi/js/login-min.js)
VELOCE_JS = (
    'getParameter:function(){return JSON.stringify({login_method:"onetap",'
    'login_params:{agree:"1"}})},'
    'login:{login_api:"/wi2auth/xhr/login",login_uri:"./",'
    'landing_page_api:"/wi2auth/xhr/landingpage"}'
)


class FakeResponse:
    def __init__(self, status=200, payload=None, text=None):
        self.status_code = status
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json})
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def veloce_ctx(session):
    return PortalContext(
        session=session,
        portal_url="https://service.wi2.ne.jp/freewifi/veloce-wifi/index.html",
        html="<html><body><a id='login'>agree</a></body></html>",
        scripts={"login-min.js": VELOCE_JS},
        ssid="Wi2premium",
    )


def test_onetap_matches_veloce_and_sends_the_exact_payload():
    session = FakeSession(FakeResponse(200, {"result": True, "uri": "./landing.html"}))
    ctx = veloce_ctx(session)

    handler = Wi2OneTap()
    assert handler.matches(ctx)
    handler.login(ctx)

    assert session.calls == [
        {
            "url": "https://service.wi2.ne.jp/wi2auth/xhr/login",
            "json": {"login_method": "onetap", "login_params": {"agree": "1"}},
        }
    ]


def test_http_200_with_result_false_is_a_failure():
    """The wicafe bug: Wi2 rejects a login with HTTP 200 and result:false.

    wicafe checks only the status code and reports success.
    """
    session = FakeSession(
        FakeResponse(200, {"result": False, "message": "接続できませんでした"})
    )
    ctx = veloce_ctx(session)

    with pytest.raises(PortalChanged, match="rejected"):
        Wi2OneTap().login(ctx)


@pytest.mark.parametrize("value", [1, "1", True, "true"])
def test_all_success_forms_the_portal_accepts(value):
    check_wi2_result(FakeResponse(200, {"result": value}), "test")


def test_non_json_response_is_portal_changed():
    with pytest.raises(PortalChanged, match="not JSON"):
        check_wi2_result(FakeResponse(200, None, text="<html>gateway error</html>"), "t")


def test_bad_status_is_portal_changed():
    with pytest.raises(PortalChanged, match="HTTP 200"):
        check_wi2_result(FakeResponse(502, {"result": True}), "t")


def test_connection_error_is_a_retryable_blip():
    session = FakeSession(requests.ConnectionError("reset"))
    with pytest.raises(NetworkBlip):
        Wi2OneTap().login(veloce_ctx(session))


def test_generic_discovers_method_and_api_from_the_real_bundle():
    session = FakeSession(FakeResponse(200, {"result": "true"}))
    ctx = veloce_ctx(session)

    Wi2Generic().login(ctx)

    assert session.calls[0]["url"] == "https://service.wi2.ne.jp/wi2auth/xhr/login"
    assert session.calls[0]["json"]["login_method"] == "onetap"


def test_generic_reports_when_nothing_is_discoverable():
    ctx = PortalContext(
        session=FakeSession(FakeResponse(200, {"result": True})),
        portal_url="https://service.wi2.ne.jp/freewifi/unknown/",
        html="<html>no hints here</html>",
    )
    with pytest.raises(PortalChanged, match="no login_method"):
        Wi2Generic().login(ctx)


def test_registry_is_ordered_and_specific_handlers_win():
    names = [h.name for h in registry()]
    assert names.index("wi2-onetap") < names.index("wi2-generic")


def test_candidates_for_veloce():
    ctx = veloce_ctx(FakeSession(FakeResponse(200, {"result": True})))
    names = [h.name for h in candidates(ctx)]
    assert names[0] == "wi2-onetap"
    assert "wi2-generic" in names
