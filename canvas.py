"""Thin, read-only Canvas REST API v1 client.

Handles auth (Bearer token), a real User-Agent, per_page pagination via the
Link header, and sane timeouts. Raises CanvasError with a human-readable
message on auth/permission/not-found failures so the MCP layer can surface
something useful instead of a raw stack trace.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

# Canvas asks integrations to send a real User-Agent. Identify ourselves.
USER_AGENT = "school-mcp/1.0 (personal read-only Canvas client)"

_LINK_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


class CanvasError(Exception):
    """Human-readable Canvas failure (auth, permission, not found, etc.)."""


class CanvasClient:
    def __init__(
        self,
        base_url: str,
        token: str = "",
        *,
        session_cookie: str = "",
        timeout: float = 30.0,
    ):
        if not base_url:
            raise CanvasError(
                "CANVAS_BASE_URL is not set. Put your UChicago Canvas domain "
                "(e.g. https://canvas.uchicago.edu) in .env."
            )
        if not token and not session_cookie:
            raise CanvasError(
                "No Canvas auth configured. Set CANVAS_TOKEN, or (since UChicago "
                "has disabled student self-service tokens) set CANVAS_SESSION to "
                "the Cookie header copied from your logged-in browser. See README."
            )
        self.base_url = base_url.rstrip("/")
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        if token:
            # Preferred: official personal access token.
            self.auth_mode = "token"
            headers["Authorization"] = f"Bearer {token}"
        else:
            # Fallback: reuse the browser session. session_cookie is the raw
            # Cookie request header copied from a logged-in Canvas tab.
            self.auth_mode = "cookie"
            headers["Cookie"] = session_cookie.strip()
        self._client = httpx.Client(
            base_url=f"{self.base_url}/api/v1",
            headers=headers,
            timeout=timeout,
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "CanvasClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---- low-level ---------------------------------------------------------

    def _auth_failed_msg(self) -> str:
        if self.auth_mode == "cookie":
            return (
                "Canvas rejected the session cookie (expired or invalid). Re-copy "
                "the Cookie header from a freshly logged-in Canvas tab into "
                "CANVAS_SESSION. Browser sessions expire on logout and after a "
                "timeout, so this needs an occasional refresh."
            )
        return (
            "Canvas returned 401 Unauthorized. Your token is invalid/expired, "
            "or UChicago has disabled student self-service access tokens. If you "
            "can't generate a token, use the CANVAS_SESSION cookie fallback (see README)."
        )

    def _check_not_login_page(self, resp: httpx.Response) -> None:
        """Cookie expiry redirects to an HTML login page with a 200 status.

        Detect that (instead of returning unparseable HTML) so the user gets a
        clear 'refresh your cookie' message.
        """
        ctype = resp.headers.get("Content-Type", "")
        if "application/json" in ctype:
            return
        final = str(resp.url).lower()
        if "/login" in final or "saml" in final or "text/html" in ctype:
            raise CanvasError(self._auth_failed_msg())

    def _raise_for_status(self, resp: httpx.Response) -> None:
        if resp.status_code == 401:
            raise CanvasError(self._auth_failed_msg())
        if resp.status_code == 403:
            raise CanvasError(
                "Canvas returned 403 Forbidden. The token is valid but lacks "
                "permission for this resource (or you've hit a rate limit)."
            )
        if resp.status_code == 404:
            raise CanvasError(
                "Canvas returned 404 Not Found. Check the course/assignment id."
            )
        if resp.status_code >= 400:
            raise CanvasError(
                f"Canvas returned {resp.status_code}: {resp.text[:300]}"
            )

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """Single GET returning parsed JSON."""
        try:
            resp = self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise CanvasError(f"Network error talking to Canvas: {exc}") from exc
        self._raise_for_status(resp)
        self._check_not_login_page(resp)
        return resp.json()

    def get_paginated(
        self, path: str, params: dict[str, Any] | None = None
    ) -> list[Any]:
        """GET that follows Link rel="next" and concatenates list results."""
        params = dict(params or {})
        params.setdefault("per_page", 100)
        results: list[Any] = []
        url: str | None = path
        first = True
        while url:
            try:
                if first:
                    resp = self._client.get(url, params=params)
                    first = False
                else:
                    # Subsequent pages: full URL from Link header.
                    resp = self._client.get(url)
            except httpx.HTTPError as exc:
                raise CanvasError(f"Network error talking to Canvas: {exc}") from exc
            self._raise_for_status(resp)
            self._check_not_login_page(resp)
            data = resp.json()
            if isinstance(data, list):
                results.extend(data)
            else:
                results.append(data)
            url = self._next_link(resp)
        return results

    @staticmethod
    def _next_link(resp: httpx.Response) -> str | None:
        link = resp.headers.get("Link") or resp.headers.get("link")
        if not link:
            return None
        m = _LINK_NEXT_RE.search(link)
        return m.group(1) if m else None

    # ---- self-test ---------------------------------------------------------

    def whoami(self) -> dict[str, Any]:
        return self.get("/users/self/profile")
