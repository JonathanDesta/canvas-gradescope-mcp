"""Read-only, session-based Gradescope client.

Gradescope has NO official API. This logs in like a browser (or reuses a
session cookie) and parses HTML. It is inherently more fragile than the Canvas
module: when Gradescope changes its markup, parsing here may break. Every parse
is wrapped so we return a clear "needs an update" error rather than silent or
wrong data.

Auth options (from .env):
  - GRADESCOPE_EMAIL + GRADESCOPE_PASSWORD  -> form login
  - GRADESCOPE_SESSION                      -> a saved session cookie value
SSO note: if you sign into Gradescope via UChicago SSO ("School Credentials"),
there may be no standalone Gradescope password a script can use. In that case
either set a direct Gradescope password (Account -> set/reset password) or
export the session cookie from your browser into GRADESCOPE_SESSION.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

BASE = "https://www.gradescope.com"
USER_AGENT = (
    "Mozilla/5.0 (compatible; school-mcp/1.0; personal read-only Gradescope client)"
)
# Gradescope's Rails session cookie name.
SESSION_COOKIE = "_gradescope_session"


class GradescopeError(Exception):
    """Human-readable Gradescope failure (auth, SSO, parse, network)."""


class GradescopeParseError(GradescopeError):
    """The page loaded but its layout no longer matches what we parse."""


class GradescopeClient:
    def __init__(
        self,
        *,
        email: str | None = None,
        password: str | None = None,
        session_cookie: str | None = None,
        timeout: float = 30.0,
    ):
        self._email = email
        self._password = password
        self._session_cookie = session_cookie
        self._client = httpx.Client(
            base_url=BASE,
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
            follow_redirects=True,
        )
        self._logged_in = False

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "GradescopeClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---- auth --------------------------------------------------------------

    def ensure_login(self) -> None:
        if self._logged_in:
            return
        if self._session_cookie:
            self._client.cookies.set(SESSION_COOKIE, self._session_cookie, domain="www.gradescope.com")
            if self._is_authenticated():
                self._logged_in = True
                return
            raise GradescopeError(
                "GRADESCOPE_SESSION cookie was set but Gradescope did not accept it "
                "(it may be expired). Re-export the '_gradescope_session' cookie from "
                "your browser while logged in, or use email/password instead."
            )
        if self._email and self._password:
            self._password_login()
            self._logged_in = True
            return
        raise GradescopeError(
            "No Gradescope credentials configured. Set GRADESCOPE_EMAIL + "
            "GRADESCOPE_PASSWORD, or GRADESCOPE_SESSION, in .env. "
            "(Canvas works independently — this only affects Gradescope tools.)"
        )

    def _password_login(self) -> None:
        try:
            page = self._client.get("/login")
        except httpx.HTTPError as exc:
            raise GradescopeError(f"Network error reaching Gradescope login: {exc}") from exc
        token = self._csrf_token(page.text)
        if not token:
            raise GradescopeParseError(
                "Couldn't find the login CSRF token on the Gradescope login page. "
                "The login page layout may have changed."
            )
        try:
            resp = self._client.post(
                "/login",
                data={
                    "utf8": "✓",
                    "authenticity_token": token,
                    "session[email]": self._email,
                    "session[password]": self._password,
                    "session[remember_me]": "0",
                    "commit": "Log In",
                    "session[remember_me_sso]": "0",
                },
            )
        except httpx.HTTPError as exc:
            raise GradescopeError(f"Network error during Gradescope login: {exc}") from exc

        if self._is_authenticated():
            return

        # Still on a login/SSO page -> figure out why and tell the user clearly.
        text = resp.text.lower()
        if "sso" in text or "school credentials" in text or "saml" in text:
            raise GradescopeError(
                "Gradescope login failed and the page mentions SSO / 'School "
                "Credentials'. Your account likely signs in through UChicago SSO, "
                "which a script can't drive with a password. Either: (a) set a "
                "direct Gradescope password via Account -> set/reset password and "
                "use GRADESCOPE_EMAIL + GRADESCOPE_PASSWORD, or (b) export the "
                "'_gradescope_session' cookie from your browser and put it in "
                "GRADESCOPE_SESSION."
            )
        raise GradescopeError(
            "Gradescope login failed (email/password rejected). Double-check the "
            "credentials in .env. If you normally sign in with 'School Credentials' "
            "(UChicago SSO), there may be no standalone Gradescope password — set one "
            "via Account -> reset password, or use GRADESCOPE_SESSION instead."
        )

    def _is_authenticated(self) -> bool:
        """Hitting /account redirects to /login when not authenticated."""
        try:
            resp = self._client.get("/account")
        except httpx.HTTPError:
            return False
        return resp.status_code == 200 and "/login" not in str(resp.url)

    @staticmethod
    def _csrf_token(html: str) -> str | None:
        soup = BeautifulSoup(html, "html.parser")
        # Prefer the login form's authenticity_token; fall back to meta tag.
        el = soup.find("input", attrs={"name": "authenticity_token"})
        if el and el.get("value"):
            return el["value"]
        meta = soup.find("meta", attrs={"name": "csrf-token"})
        if meta and meta.get("content"):
            return meta["content"]
        return None

    # ---- scraping ----------------------------------------------------------

    def _get_soup(self, path: str) -> BeautifulSoup:
        self.ensure_login()
        try:
            resp = self._client.get(path)
        except httpx.HTTPError as exc:
            raise GradescopeError(f"Network error fetching {path}: {exc}") from exc
        if "/login" in str(resp.url):
            raise GradescopeError(
                "Gradescope redirected to login — the session expired. "
                "Refresh GRADESCOPE_SESSION or re-check credentials."
            )
        if resp.status_code == 404:
            raise GradescopeError(f"Gradescope page not found: {path}")
        if resp.status_code >= 400:
            raise GradescopeError(f"Gradescope returned {resp.status_code} for {path}")
        return BeautifulSoup(resp.text, "html.parser")

    def list_courses(self) -> list[dict[str, Any]]:
        soup = self._get_soup("/account")
        try:
            courses: list[dict[str, Any]] = []
            seen: set[str] = set()
            for box in soup.select("a.courseBox"):
                href = box.get("href", "")
                if "/courses/" not in href:
                    continue
                cid = href.rstrip("/").split("/courses/")[-1].split("/")[0]
                if not cid.isdigit() or cid in seen:
                    continue
                seen.add(cid)
                short = box.select_one(".courseBox--shortname")
                name = box.select_one(".courseBox--name")
                term_el = box.find_parent(class_="courseList")
                courses.append(
                    {
                        "id": cid,
                        "short_name": _text(short),
                        "name": _text(name),
                        "url": urljoin(BASE, href),
                    }
                )
            return courses
        except GradescopeError:
            raise
        except Exception as exc:  # noqa: BLE001 - convert any parse error
            raise GradescopeParseError(
                f"Gradescope parsing failed on the courses page — needs an update ({exc})."
            ) from exc

    def list_assignments(self, course_id: str) -> list[dict[str, Any]]:
        soup = self._get_soup(f"/courses/{course_id}")
        try:
            table = soup.find("table", id="assignments-student-table")
            if table is None:
                # Some course pages use a different container; try a generic table.
                table = soup.find("table")
            if table is None:
                raise GradescopeParseError(
                    "No assignments table found on the Gradescope course page."
                )
            assignments: list[dict[str, Any]] = []
            body = table.find("tbody") or table
            for row in body.find_all("tr"):
                cells = row.find_all(["th", "td"])
                if not cells:
                    continue
                name_cell = cells[0]
                link = name_cell.find("a")
                name = _text(link) or _text(name_cell)
                if not name:
                    continue
                a_id = None
                if link and link.get("href") and "/assignments/" in link["href"]:
                    a_id = link["href"].rstrip("/").split("/assignments/")[-1].split("/")[0]
                status = _submission_status(row)
                due, release = _due_and_release(row)
                assignments.append(
                    {
                        "id": a_id,
                        "name": name,
                        "status": status,
                        "due_at": due,
                        "released_score": release,
                    }
                )
            return assignments
        except GradescopeError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise GradescopeParseError(
                f"Gradescope parsing failed on course {course_id} — needs an update ({exc})."
            ) from exc


def _text(el: Any) -> str:
    return el.get_text(strip=True) if el is not None else ""


def _submission_status(row: Any) -> str:
    """Best-effort read of the submission-status cell."""
    el = row.select_one(".submissionStatus, .submissionStatus--text, td.submissionStatus")
    txt = _text(el)
    if txt:
        return txt
    # Fall back: look for common status words in the row.
    row_text = row.get_text(" ", strip=True).lower()
    for marker in ("submitted", "no submission", "late", "ungraded", "graded"):
        if marker in row_text:
            return marker
    return "unknown"


def _due_and_release(row: Any) -> tuple[str | None, str | None]:
    """Pull due date and released score text if present.

    Gradescope encodes due dates in elements with datetime attributes inside the
    submissionTimeChart; scores appear as 'x / y'. Both are best-effort.
    """
    due = None
    time_el = row.find("time")
    if time_el and time_el.get("datetime"):
        due = time_el["datetime"]
    else:
        date_el = row.select_one(".submissionTimeChart--dueDate, .progressBar--caption")
        if date_el:
            due = _text(date_el) or None

    score = None
    score_el = row.select_one(".submissionStatus--score, .score")
    if score_el:
        score = _text(score_el) or None
    return due, score
