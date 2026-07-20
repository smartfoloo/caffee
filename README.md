# caffee

Auto-reconnect for Wi2 café Wi-Fi in Japan — Starbucks, Veloce, Doutor, Excelsior,
Saint Marc. Instead of clicking through the login page every few hours, this keeps
you online in the background.

macOS only for now.

> Read and accept the Terms of Service of the Wi-Fi you use this with.

## Install

You need Python 3.11 or newer.

```sh
cd ~/caffee
python3 -m venv .venv           # make an isolated Python for this project
.venv/bin/pip install -e .      # install caffee into it
```

That gives you a `caffee` command at `.venv/bin/caffee`. Either use that full path
or add it to your `PATH`.

No certificates, no proxy, no admin password needed.

## Try it

```sh
.venv/bin/caffee status
```

Prints your Wi-Fi interface, the network you're on, and what caffee can see.
Safe to run anywhere — it changes nothing.

## Commands

| command | what it does |
|---|---|
| `caffee run` | stay online: watch the network, log back in when needed |
| `caffee install` | run `caffee run` at login, forever (LaunchAgent) |
| `caffee uninstall` | stop it starting at login |
| `caffee service` | is the background service loaded, and running? |
| `caffee status` | current Wi-Fi, network, proxy state |
| `caffee recon` | look at a café's login page and figure out how it works |
| `caffee netinfo` | low-level network details (DHCP, gateway, DNS) |
| `caffee unproxy` | emergency: undo a proxy change that got left behind |

## Staying online

```sh
.venv/bin/caffee run          # foreground, Ctrl-C to stop — watch it work first
.venv/bin/caffee install      # then hand it to launchd
```

`install` is the step that makes caffee automatic. Installing the Python package
gives you a command and nothing else; nothing runs in the background until you
run `install`.

Once installed it starts at login, restarts if it exits, and logs to
`~/.local/state/caffee/caffee.log`.

**Wi2 free sessions expire after about an hour.** caffee doesn't track that
clock — an expired session looks exactly like a fresh arrival, because the next
plain-HTTP request gets intercepted again. It polls every 30s, sees the portal,
and logs back in. The same code path covers a dropped connection and walking
into a different café.

It only logs in on the SSIDs in `known_ssids` (see Config below). On any other
captive portal it notes what it saw and does nothing — accepting terms of
service is your call, not the daemon's.

If the connection drops entirely, it rejoins the strongest known SSID after 3
failed checks, and bounces the radio if the rejoin doesn't take.

## Config

Optional, at `~/.config/caffee/config.toml`. The defaults work unconfigured.

```toml
poll_interval_online = 30      # seconds between checks while online
poll_interval_portal = 3       # seconds between checks while logging in

[wifi]
known_ssids = ["Wi2premium", "Wi2_free_at_STARBUCKS"]
rejoin_after_failures = 3

[login]
email = "a@example.com"        # only used by the Shinkansen flow

[notify]
on_reconnect = true            # macOS notification when it reconnects you
```

## Teaching caffee a new café

If a café doesn't work yet, run this **while joined to its Wi-Fi but before
logging in**:

```sh
.venv/bin/caffee recon --wait 120
```

It reads the café's login page and its JavaScript, then reports how the login
actually works. It saves the details to
`~/.local/state/caffee/captures/`. Send me that file (or open an issue) and it
becomes a supported café.

`recon` only reads. It cannot break your connection.

## Status

| part | state |
|---|---|
| Wi-Fi control (join, scan, power) | done |
| Connectivity detection | done |
| `recon` portal inspection | done |
| Login handlers (Wi2 onetap, Shinkansen, generic) | done |
| The background loop that ties it together | done |
| Auto-start at login | done |

The loop is tested against fakes, not yet against a full hour of real café
uptime. The piece most likely to need adjusting is which handler matches at a
venue that isn't Veloce — if that happens, `caffee recon` on that network will
say why.

## Notes from testing on real Wi2 networks

These are measured, not guessed, and each one broke an earlier version of this
tool.

**Your login is tied to your device, not the network.** Forgetting the Wi-Fi and
rejoining does *not* bring the login page back — Wi2 remembers your MAC address
and silently lets you in. To actually test against a fresh login, change your MAC:
System Settings → Wi-Fi → the network → Details → Private Wi-Fi Address → toggle
it. Otherwise you're testing against a device Wi2 already trusts.

**DNS doesn't work before you log in.** Hostname lookups fail entirely, so the
usual "can I reach example.com?" check reports "no network" and gives up. caffee
falls back to probing raw IPs and the local gateway, which need no DNS.

**A failed login still returns HTTP 200.** Wi2 replies to a *rejected* login with
a success status code and `{"result": false}` in the body. Checking only the
status code — which wicafe does — reports success on failure. caffee checks the
body, the same way the portal's own JavaScript does.

**The login popup leaves no browser history.** It's a separate macOS window
(Captive Network Assistant), so there's no URL to recover afterwards. You have to
catch it live.

## Development

```sh
.venv/bin/python -m pytest tests/ -q
```

Adding a café = one new file in `caffee/handlers/`. A `@register` decorator picks
it up; no other file needs changing.

### `caffee capture` — don't use it

There's a mitmproxy-based capture command, gated behind `--i-know`. It does not
work on captive portals: macOS hides the login popup while a proxy is set, and an
unauthenticated network blocks the proxy's own traffic. You end up with no login
page *and* no internet. `recon` replaced it. If capture ever does strand you,
`caffee unproxy` restores your settings.
