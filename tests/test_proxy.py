import subprocess

from caffee import proxy

BLANK = """Enabled: No
Server:
Port: 0
Authenticated Proxy Enabled: 0
"""

SET = """Enabled: Yes
Server: 10.0.0.1
Port: 3128
Authenticated Proxy Enabled: 0
"""

SERVICE_ORDER = """An asterisk (*) denotes that a network service is disabled.
(1) Thunderbolt Bridge
(Hardware Port: Thunderbolt Bridge, Device: bridge0)

(2) Wi-Fi
(Hardware Port: Wi-Fi, Device: en0)

(3) Netflix VPN
(Hardware Port: IPSec, Device: )
"""


def _fake_run(stdout):
    def run(*a, **k):
        return subprocess.CompletedProcess(a[0], 0, stdout=stdout, stderr="")

    return run


def test_blank_server_does_not_absorb_next_line(monkeypatch):
    """Regression: \\s* used to capture 'Port: 0' as the server name."""
    monkeypatch.setattr(subprocess, "run", _fake_run(BLANK))
    state = proxy._get("Wi-Fi", "webproxy")
    assert state.enabled is False
    assert state.server == ""
    assert state.port == "0"


def test_configured_proxy_is_read(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(SET))
    state = proxy._get("Wi-Fi", "webproxy")
    assert state.enabled is True
    assert state.server == "10.0.0.1"
    assert state.port == "3128"


def test_service_for_device(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run(SERVICE_ORDER))
    assert proxy.service_for_device("en0") == "Wi-Fi"
    assert proxy.service_for_device("bridge0") == "Thunderbolt Bridge"


def test_service_for_unknown_device(monkeypatch):
    from caffee.errors import WifiError

    monkeypatch.setattr(subprocess, "run", _fake_run(SERVICE_ORDER))
    try:
        proxy.service_for_device("en9")
    except WifiError:
        pass
    else:
        raise AssertionError("expected WifiError")


def test_backup_roundtrip():
    original = proxy.Backup(
        service="Wi-Fi",
        web=proxy.ProxyState(True, "10.0.0.1", "3128"),
        secure=proxy.ProxyState(False, "", "0"),
    )
    assert proxy.Backup.from_json(original.to_json()) == original


def test_set_applies_server_before_state(monkeypatch):
    """networksetup -setwebproxy implicitly enables the proxy, so the
    -setwebproxystate call must run afterwards to restore a disabled proxy."""
    calls = []

    def record(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", record)
    proxy._set("Wi-Fi", "webproxy", proxy.ProxyState(False, "", "0"))

    assert [c[1] for c in calls] == ["-setwebproxy", "-setwebproxystate"]
    assert calls[-1][-1] == "off"
