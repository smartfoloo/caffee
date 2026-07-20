"""caffee command line."""

from __future__ import annotations

import argparse
import sys

from caffee import __version__, log


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="caffee", description="Auto-reconnect for Wi2 cafe captive portals"
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    cap = sub.add_parser(
        "capture", help="[advanced] proxy capture — breaks captive networks"
    )
    cap.add_argument(
        "--i-know",
        action="store_true",
        dest="acknowledged",
        help="proceed despite the captive-network warning",
    )
    cap.add_argument(
        "--duration",
        type=int,
        default=None,
        help="stop automatically after N seconds (default: run until Ctrl-C)",
    )
    cap.add_argument(
        "--skip-ca-check",
        action="store_true",
        help="capture even if mitmproxy's CA is untrusted (HTTPS will be opaque)",
    )

    rec = sub.add_parser(
        "recon", help="inspect the captive portal (no system changes, no CA)"
    )
    rec.add_argument(
        "--url",
        default=None,
        help="portal URL to inspect (default: discover it by probing)",
    )
    rec.add_argument(
        "--wait",
        type=int,
        default=0,
        metavar="SECONDS",
        help="keep polling until a portal appears (start this, then join the wifi)",
    )

    run = sub.add_parser(
        "run", help="stay online: watch the network and log back in as needed"
    )
    run.add_argument(
        "--once",
        action="store_true",
        help="run a single check and exit (useful for testing)",
    )

    sub.add_parser("install", help="start caffee at login (installs a LaunchAgent)")
    sub.add_parser("uninstall", help="stop caffee starting at login")

    svc = sub.add_parser("service", help="inspect the background service")
    svc.add_argument("action", choices=["status"], nargs="?", default="status")

    sub.add_parser(
        "netinfo", help="dump DHCP/route info incl. the captive-portal URL"
    )
    sub.add_parser("status", help="show wifi and connectivity state")
    sub.add_parser("unproxy", help="restore proxy settings left by a killed capture")

    args = parser.parse_args(argv)
    log.setup(verbose=args.verbose)

    if args.command == "capture":
        from caffee.capture import capture

        capture(
            duration=args.duration,
            skip_ca_check=args.skip_ca_check,
            acknowledged=args.acknowledged,
        )
        return 0

    if args.command == "run":
        from caffee import daemon

        try:
            return daemon.run(once=args.once)
        except daemon.AlreadyRunning as exc:
            print(f"{exc}\nStop it with `caffee uninstall`, or kill the other process.")
            return 1
        except KeyboardInterrupt:
            return 0

    if args.command == "install":
        from caffee import service

        return service.install()

    if args.command == "uninstall":
        from caffee import service

        return service.uninstall()

    if args.command == "service":
        from caffee import service

        return service.status()

    if args.command == "recon":
        return _recon(args.url, args.wait)

    if args.command == "netinfo":
        return _netinfo()

    if args.command == "status":
        return _status()

    if args.command == "unproxy":
        from caffee import proxy

        if proxy.restore_stale_backup():
            print("Restored proxy settings.")
        else:
            print("No leftover proxy backup — nothing to restore.")
        return 0

    parser.error(f"unknown command {args.command!r}")
    return 2


def _netinfo() -> int:
    import json

    from caffee import netinfo
    from caffee.paths import CAPTURE_DIR, ensure_dirs

    data = netinfo.report()
    print(f"interface          : {data['interface']}")
    print(f"ssid               : {data['ssid'] or '(not associated)'}")
    print(f"captive_portal_url : {data['captive_portal_url'] or '(none advertised)'}")
    print(f"routers            : {', '.join(data['routers']) or '(none)'}")
    print(f"nameservers        : {', '.join(data['nameservers']) or '(none)'}")

    if data["captive_portal_url"]:
        print(f"\nFound it. Inspect with:\n  caffee recon --url {data['captive_portal_url']}")
    elif data["routers"]:
        print(
            "\nNo portal URL advertised. The gateway is worth trying directly:\n"
            + "\n".join(f"  caffee recon --url http://{r}/" for r in data["routers"])
        )

    ensure_dirs()
    from datetime import datetime

    path = CAPTURE_DIR / f"netinfo-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(data, indent=2))
    print(f"\nsaved to {path}")
    return 0


def _wait_for_portal(seconds: int):
    """Poll until a portal shows up. Lets the user start this, then join."""
    import time

    from caffee import connectivity

    deadline = time.monotonic() + seconds
    attempt = 0
    while True:
        link = connectivity.link_state()
        result = connectivity.probe()
        attempt += 1
        # Log link state per poll: "no IP" means still associating, which is a
        # very different problem from "associated but blocked by a portal".
        print(
            f"  [{attempt:>3}] {result.status.value:<8} "
            f"ssid={link['ssid'] or '-'} ip={link['ip'] or '-'} "
            f"gw={link['gateway'] or '-'}  {result.detail}"
        )
        if result.status is connectivity.Status.PORTAL:
            return result
        if time.monotonic() >= deadline:
            return result
        time.sleep(3)


def _recon(url: str | None, wait: int = 0) -> int:
    from caffee import connectivity, recon
    from caffee.wifi import backend as wifi

    ssid = wifi.current_ssid()

    if url is None:
        if wait:
            print(f"waiting up to {wait}s for a captive portal — join the wifi now\n")
            result = _wait_for_portal(wait)
        else:
            result = connectivity.probe()
            print(f"network   : {result.status.value}  {result.detail}")

        if result.status is connectivity.Status.ONLINE:
            print(
                "\nAlready online — there is no portal to inspect.\n\n"
                "Note that forgetting the network is NOT enough: Wi2 ties auth\n"
                "to your MAC address and will silently re-authenticate you.\n"
                "To force the portal to appear, change your MAC:\n"
                "  System Settings > Wi-Fi > (network) > Details >\n"
                "  Private Wi-Fi Address -> toggle Fixed <-> Rotating\n"
                "then re-join and run `caffee recon --wait 120`."
            )
            return 1
        if result.status is connectivity.Status.OFFLINE:
            print(
                "\nNo portal found.\n"
                f"  {result.detail}\n\n"
                "If you just joined, the network may still be settling — retry "
                "with `caffee recon --wait 120`.\n"
                "If this persists, the portal may not intercept plain HTTP; "
                "open any http:// site in a browser, then pass the URL it "
                "lands on with --url."
            )
            return 1
        url = result.portal_url

    if not url:
        print("Could not determine a portal URL; pass one with --url.")
        return 1

    print(f"portal    : {url}")
    data = recon.analyse(url, ssid)

    print(f"\nredirect chain ({len(data.hops)} hops):")
    for hop in data.hops:
        arrow = f" -> {hop.location}" if hop.location else ""
        print(f"  {hop.status}  {hop.url}{arrow}")

    print(f"\nscripts fetched : {len(data.scripts)}")
    print(f"login_method    : {data.login_methods or '(none found)'}")
    print(f"auth endpoints  : {data.auth_endpoints or '(none found)'}")
    print(f"forms           : {len(data.forms)}")

    path = recon.save(data, ssid)
    print(f"\nsaved to {path}")
    return 0


def _status() -> int:
    from caffee import proxy
    from caffee.wifi import backend as wifi

    device = wifi.interface()
    ssid = wifi.current_ssid(device)
    print(f"interface : {device}")
    print(f"ssid      : {ssid or '(not associated)'}")

    try:
        service = proxy.service_for_device(device)
        web = proxy._get(service, "webproxy")
        print(f"proxy     : {'ON ' + web.server + ':' + web.port if web.enabled else 'off'}")
    except Exception as exc:  # noqa: BLE001 - status should never hard-fail
        print(f"proxy     : unknown ({exc})")

    if proxy.read_backup() is not None:
        print("warning   : leftover proxy backup present — run `caffee unproxy`")

    networks = wifi.scan(device)
    if networks:
        print("visible   :")
        for net in networks[:8]:
            rssi = f"{net.rssi} dBm" if net.rssi is not None else "?"
            print(f"  {net.ssid:<32} {rssi:>9}  {net.security or ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
