import os
from unittest.mock import Mock

import pytest

from caffee import connectivity, daemon
from caffee.config import Config
from caffee.connectivity import Probe, Status
from caffee.errors import LoginRejected, NetworkBlip, PortalChanged
from caffee.handlers.base import PortalContext
from caffee.wifi.darwin import Network


@pytest.fixture
def cfg():
    return Config(
        poll_interval_online=30,
        poll_interval_portal=3,
        known_ssids=["Wi2premium"],
        rejoin_after_failures=3,
        notify_on_reconnect=False,
    )


@pytest.fixture
def dae(cfg, monkeypatch):
    d = daemon.Daemon(cfg, once=True)
    # Never actually sleep in tests; record what the loop asked for instead.
    d.slept = []
    monkeypatch.setattr(d, "sleep", lambda s: d.slept.append(s))
    return d


class FakeHandler:
    priority = 10

    def __init__(self, name, error=None):
        self.name = name
        self.error = error
        self.calls = 0

    def matches(self, ctx):
        return True

    def login(self, ctx):
        self.calls += 1
        if self.error:
            raise self.error


def ctx_for(ssid="Wi2premium"):
    return PortalContext(
        session=None, portal_url="https://service.wi2.ne.jp/", ssid=ssid
    )


# ---- notifications -------------------------------------------------------


def test_notify_passes_message_as_argv_not_script_text(monkeypatch):
    """A single-quoted repr() embedded in the -e script is invalid AppleScript."""
    mock_run = Mock()
    monkeypatch.setattr(daemon.subprocess, "run", mock_run)

    daemon.notify("it's back online", title="caffee")

    args = mock_run.call_args[0][0]
    assert args[0] == "osascript"
    # The message must travel as a trailing argv item, never interpolated
    # into any of the -e script strings.
    script_text = " ".join(a for i, a in enumerate(args) if args[i - 1] == "-e")
    assert "it's back online" not in script_text
    assert args[-2:] == ["it's back online", "caffee"]


# ---- state machine ------------------------------------------------------


def test_online_polls_at_the_online_interval(dae, monkeypatch):
    monkeypatch.setattr(connectivity, "probe", lambda: Probe(Status.ONLINE))
    assert dae.tick() is Status.ONLINE
    assert dae.slept == [30]


def test_offline_counts_up_and_rejoins_at_the_threshold(dae, monkeypatch):
    monkeypatch.setattr(connectivity, "probe", lambda: Probe(Status.OFFLINE))
    rejoins = []
    monkeypatch.setattr(dae, "rejoin", lambda: rejoins.append(1) or True)

    for _ in range(2):
        dae.tick()
    assert rejoins == []

    dae.tick()
    assert rejoins == [1]
    # Streak resets so we do not rejoin on every subsequent poll.
    assert dae._offline_streak == 0


def test_second_consecutive_rejoin_escalates_to_power_cycle(dae, monkeypatch):
    """Joining an SSID we're already on is a no-op; a second rejoin in a row
    means the first one never actually got us back online, so we must bounce
    the radio instead of retrying the same no-op join."""
    joined = []
    cycled = []
    monkeypatch.setattr(daemon.wifi, "scan", lambda: [Network("Wi2premium", -50, None)])
    monkeypatch.setattr(daemon.wifi, "join", lambda ssid: joined.append(ssid))
    monkeypatch.setattr(daemon.wifi, "cycle_power", lambda: cycled.append(1))

    assert dae.rejoin() is True
    assert joined == ["Wi2premium"]
    assert cycled == []

    assert dae.rejoin() is True
    assert joined == ["Wi2premium"]  # not attempted again
    assert cycled == [1]


def test_online_tick_resets_the_rejoin_escalation_counter(dae, monkeypatch):
    monkeypatch.setattr(daemon.wifi, "scan", lambda: [Network("Wi2premium", -50, None)])
    monkeypatch.setattr(daemon.wifi, "join", lambda ssid: None)
    monkeypatch.setattr(daemon.wifi, "cycle_power", lambda: None)

    dae.rejoin()
    assert dae._rejoins_without_recovery == 1

    monkeypatch.setattr(connectivity, "probe", lambda: Probe(Status.ONLINE))
    dae.tick()
    assert dae._rejoins_without_recovery == 0


def test_going_online_clears_the_offline_streak(dae, monkeypatch):
    monkeypatch.setattr(connectivity, "probe", lambda: Probe(Status.OFFLINE))
    dae.tick()
    dae.tick()
    assert dae._offline_streak == 2

    monkeypatch.setattr(connectivity, "probe", lambda: Probe(Status.ONLINE))
    dae.tick()
    assert dae._offline_streak == 0


def test_loop_survives_an_unexpected_exception(cfg, monkeypatch):
    d = daemon.Daemon(cfg, once=True)
    monkeypatch.setattr(d, "sleep", lambda s: None)
    monkeypatch.setattr(d, "_acquire_lock", lambda: None)
    monkeypatch.setattr(d, "_install_signals", lambda: None)
    monkeypatch.setattr(d, "tick", lambda: (_ for _ in ()).throw(RuntimeError("boom")))

    assert d.run() == 0


# ---- the 1-hour case ----------------------------------------------------


def test_expired_session_is_detected_and_relogged(dae, monkeypatch):
    """A Wi2 session expiring mid-use looks like a fresh portal, and is."""
    handler = FakeHandler("wi2-onetap")
    monkeypatch.setattr(
        connectivity,
        "probe",
        lambda: Probe(Status.PORTAL, portal_url="https://service.wi2.ne.jp/"),
    )
    monkeypatch.setattr(daemon.wifi, "current_ssid", lambda: "Wi2premium")
    monkeypatch.setattr(dae, "build_context", lambda url, ssid: ctx_for(ssid))
    monkeypatch.setattr(daemon, "candidates", lambda ctx: [handler])
    monkeypatch.setattr(dae, "verify", lambda ssid: True)

    dae.tick()
    assert handler.calls == 1


def test_verify_trusts_the_probe_not_the_portal(dae, monkeypatch):
    """Wi2 answers a rejected login with HTTP 200, so success must be measured."""
    monkeypatch.setattr(connectivity, "probe", lambda: Probe(Status.PORTAL))
    assert dae.verify("Wi2premium") is False
    assert dae.stats.logins == 0
    assert dae.stats.failures == 1

    monkeypatch.setattr(connectivity, "probe", lambda: Probe(Status.ONLINE))
    assert dae.verify("Wi2premium") is True
    assert dae.stats.logins == 1


# ---- login scope --------------------------------------------------------


def test_unknown_ssid_is_never_logged_into(dae, monkeypatch):
    """Auto-accepting terms of service only happens on networks the user listed."""
    called = []
    monkeypatch.setattr(daemon.wifi, "current_ssid", lambda: "SomeHotelWiFi")
    monkeypatch.setattr(dae, "build_context", lambda *a: called.append(1))

    result = dae.handle_portal(Probe(Status.PORTAL, portal_url="http://portal/"))
    assert result is False
    assert called == []


def test_portal_without_a_url_does_not_crash(dae, monkeypatch):
    monkeypatch.setattr(daemon.wifi, "current_ssid", lambda: "Wi2premium")
    assert dae.handle_portal(Probe(Status.PORTAL, portal_url=None)) is False


# ---- error recovery paths ----------------------------------------------


def test_network_blip_retries_the_same_handler(dae):
    handler = FakeHandler("blippy", error=NetworkBlip("timeout"))
    assert dae.attempt_login(ctx_for(), [handler]) is False
    assert handler.calls == daemon.BLIP_RETRIES + 1


def test_portal_changed_falls_through_to_the_next_handler(dae, monkeypatch):
    monkeypatch.setattr(dae, "dump_failure", lambda *a: None)
    broken = FakeHandler("stale", error=PortalChanged("drifted"))
    working = FakeHandler("generic")

    assert dae.attempt_login(ctx_for(), [broken, working]) is True
    # Not retried — a drifted flow will not un-drift.
    assert broken.calls == 1
    assert working.calls == 1


def test_login_rejected_stops_immediately(dae):
    """Quota exhausted: hammering the portal cannot help and looks abusive."""
    rejecting = FakeHandler("rejected", error=LoginRejected("quota"))
    never = FakeHandler("never")

    assert dae.attempt_login(ctx_for(), [rejecting, never]) is False
    assert never.calls == 0
    assert daemon.MAX_BACKOFF in dae.slept


def test_backoff_grows_and_is_capped(dae):
    for _ in range(20):
        dae._backoff()
    assert dae.slept[0] == 6
    assert dae.slept[1] == 12
    assert max(dae.slept) == daemon.MAX_BACKOFF


# ---- --once mode ----------------------------------------------------


def test_sleep_is_a_noop_when_once(cfg):
    """`caffee run --once` must return immediately, not block for a full poll interval."""
    d = daemon.Daemon(cfg, once=True)
    d.sleep(30)  # real sleep(), unpatched — should return without waiting


def test_sleep_still_waits_when_not_once(cfg, monkeypatch):
    d = daemon.Daemon(cfg, once=False)
    waited = []
    monkeypatch.setattr(d._stop, "wait", lambda s: waited.append(s))
    d.sleep(30)
    assert waited == [30]


# ---- single instance ----------------------------------------------------


def test_second_daemon_cannot_start(cfg, tmp_path, monkeypatch):
    """A LaunchAgent and a hand-started run would otherwise double up."""
    monkeypatch.setattr(daemon, "LOCK_FILE", tmp_path / "daemon.lock")
    monkeypatch.setattr(daemon, "ensure_dirs", lambda: None)

    first = daemon.Daemon(cfg)
    first._acquire_lock()

    with pytest.raises(daemon.AlreadyRunning):
        daemon.Daemon(cfg)._acquire_lock()


def test_losing_daemon_does_not_truncate_the_winners_pid(cfg, tmp_path, monkeypatch):
    """Opening the lock file with 'w' would wipe the running daemon's PID
    before flock() ever reports the file is already held."""
    lock_file = tmp_path / "daemon.lock"
    monkeypatch.setattr(daemon, "LOCK_FILE", lock_file)
    monkeypatch.setattr(daemon, "ensure_dirs", lambda: None)

    first = daemon.Daemon(cfg)
    first._acquire_lock()

    with pytest.raises(daemon.AlreadyRunning):
        daemon.Daemon(cfg)._acquire_lock()

    assert lock_file.read_text() == str(os.getpid())
