"""Wi2 (Wire and Wireless) login flows."""

from __future__ import annotations

import logging
import re

import requests

from caffee.errors import LoginRejected, NetworkBlip, PortalChanged
from caffee.handlers.base import PortalContext, check_wi2_result, register

log = logging.getLogger(__name__)

WI2_HOST = "service.wi2.ne.jp"
DEFAULT_LOGIN_API = "/wi2auth/xhr/login"

LOGIN_METHOD_RE = re.compile(r"""login_method["'\s:]+["']([A-Za-z0-9_-]+)["']""")
LOGIN_API_RE = re.compile(r"""login_api["'\s:]+["'](/[A-Za-z0-9_/-]+)["']""")


def _post(ctx: PortalContext, api: str, payload: dict, who: str) -> None:
    url = api if api.startswith("http") else f"https://{WI2_HOST}{api}"
    try:
        # contentType application/json, type POST, dataType json — matching the
        # portal's own $.ajax call exactly.
        response = ctx.session.post(url, json=payload, timeout=15)
    except requests.RequestException as exc:
        raise NetworkBlip(f"{who}: POST to {url} failed: {exc}") from exc

    check_wi2_result(response, who)
    log.info("%s: logged in via %s", who, url)


@register
class Wi2OneTap:
    """The free-wifi 'agree and connect' flow.

    Confirmed against Veloce's portal
    (service.wi2.ne.jp/freewifi/veloce-wifi/), whose login-min.js contains
    literally:
        getParameter: function(){ return JSON.stringify(
            {login_method:"onetap", login_params:{agree:"1"}}) }
        login_api: "/wi2auth/xhr/login"
    """

    name = "wi2-onetap"
    priority = 10

    def matches(self, ctx: PortalContext) -> bool:
        return "onetap" in ctx.haystack

    def login(self, ctx: PortalContext) -> None:
        api = _discover_api(ctx) or DEFAULT_LOGIN_API
        _post(
            ctx,
            api,
            {"login_method": "onetap", "login_params": {"agree": "1"}},
            self.name,
        )


@register
class Wi2Shinkansen:
    """Shinkansen / rail flow: an email address instead of a tap."""

    name = "wi2-shinkansen"
    priority = 10

    def matches(self, ctx: PortalContext) -> bool:
        return "shinkansen" in ctx.portal_url.lower() or "lgovpre" in ctx.haystack

    def login(self, ctx: PortalContext) -> None:
        from caffee.config import load

        email = load().login_email
        if not email or email == "a@example.com":
            raise LoginRejected(
                f"{self.name}: no login email configured; set [login] email in "
                "~/.config/caffee/config.toml"
            )
        _post(
            ctx,
            "/wi2auth/shin_xhr/login",
            {"login_method": "lgovpre", "login_params": {"email": email, "lang": "ja"}},
            self.name,
        )


def _discover_api(ctx: PortalContext) -> str | None:
    match = LOGIN_API_RE.search(ctx.haystack)
    return match.group(1) if match else None


@register
class Wi2Generic:
    """Last-resort Wi2 handler: read the flow out of the portal's own JS.

    Wi2 portals are per-venue bundles that declare their login_method and
    login_api as string literals. Scraping them means a venue using an unknown
    method still works, and a renamed method self-heals, without a code change.

    Note the login logic is concatenated *after* a full copy of jQuery, so the
    whole bundle has to be read — Veloce's sits past the 100KB mark.
    """

    name = "wi2-generic"
    priority = 50

    def matches(self, ctx: PortalContext) -> bool:
        return WI2_HOST in ctx.portal_url or "wi2" in ctx.portal_url.lower()

    def login(self, ctx: PortalContext) -> None:
        methods = LOGIN_METHOD_RE.findall(ctx.haystack)
        if not methods:
            raise PortalChanged(f"{self.name}: no login_method found in portal assets")

        api = _discover_api(ctx) or DEFAULT_LOGIN_API
        # Prefer a method we have not already tried via a specific handler.
        ordered = sorted(set(methods), key=lambda m: m == "onetap")

        errors = []
        all_rejected = True
        for method in ordered:
            params = {"agree": "1"} if method == "onetap" else {}
            try:
                _post(
                    ctx,
                    api,
                    {"login_method": method, "login_params": params},
                    f"{self.name}[{method}]",
                )
                return
            except (PortalChanged, LoginRejected) as exc:
                all_rejected = all_rejected and isinstance(exc, LoginRejected)
                errors.append(str(exc))
                continue

        if all_rejected:
            raise LoginRejected(f"{self.name}: every discovered method was rejected: {errors}")
        raise PortalChanged(f"{self.name}: every discovered method failed: {errors}")
