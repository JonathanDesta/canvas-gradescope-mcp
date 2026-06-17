"""Personal School MCP server — read-only Canvas + Gradescope.

Exposes student-scoped, read-only tools over stdio so Claude/Cowork can read
courses, upcoming assignments, due dates, submission status, grades, and
announcements across UChicago Canvas and Gradescope.

Run modes:
  python server.py             # start the MCP stdio server
  python server.py --selftest  # verify Canvas (and Gradescope, if configured)
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

from dotenv import load_dotenv

from canvas import CanvasClient, CanvasError
from gradescope import GradescopeClient, GradescopeError

load_dotenv()

# ---- shared helpers --------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp (Canvas/Gradescope) into aware UTC."""
    if not value:
        return None
    try:
        v = value.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _dump(obj: Any) -> str:
    return json.dumps(obj, indent=2, default=str, ensure_ascii=False)


def _canvas() -> CanvasClient:
    return CanvasClient(
        base_url=os.environ.get("CANVAS_BASE_URL", ""),
        token=os.environ.get("CANVAS_TOKEN", ""),
        session_cookie=os.environ.get("CANVAS_SESSION", ""),
    )


def _gradescope() -> GradescopeClient:
    return GradescopeClient(
        email=os.environ.get("GRADESCOPE_EMAIL"),
        password=os.environ.get("GRADESCOPE_PASSWORD"),
        session_cookie=os.environ.get("GRADESCOPE_SESSION"),
    )


# ---- Canvas data functions (also used by --selftest) -----------------------


def _canvas_list_courses() -> list[dict[str, Any]]:
    with _canvas() as c:
        raw = c.get_paginated(
            "/courses",
            params={"enrollment_state": "active", "include[]": "term"},
        )
    courses = []
    for course in raw:
        if not isinstance(course, dict) or "id" not in course:
            continue
        term = course.get("term") or {}
        courses.append(
            {
                "id": course["id"],
                "name": course.get("name") or course.get("course_code"),
                "course_code": course.get("course_code"),
                "term": term.get("name"),
            }
        )
    return courses


# ---- MCP server ------------------------------------------------------------


def build_server():
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("school-mcp")

    # ===== Canvas =====

    @mcp.tool()
    def list_courses() -> str:
        """List the student's active Canvas course enrollments (id, name, term)."""
        try:
            return _dump(_canvas_list_courses())
        except CanvasError as exc:
            return f"Canvas error: {exc}"

    @mcp.tool()
    def list_todo() -> str:
        """Canvas built-in to-do list (/users/self/todo): upcoming and ungraded items."""
        try:
            with _canvas() as c:
                return _dump(c.get_paginated("/users/self/todo"))
        except CanvasError as exc:
            return f"Canvas error: {exc}"

    @mcp.tool()
    def upcoming_assignments(days: int = 14) -> str:
        """Canvas assignments across active courses due within `days`, sorted by due date."""
        try:
            courses = _canvas_list_courses()
            cutoff = _now() + timedelta(days=days)
            items: list[dict[str, Any]] = []
            with _canvas() as c:
                for course in courses:
                    try:
                        assigns = c.get_paginated(
                            f"/courses/{course['id']}/assignments",
                            params={"bucket": "upcoming"},
                        )
                    except CanvasError:
                        continue
                    for a in assigns:
                        if not isinstance(a, dict):
                            continue
                        due = _parse_dt(a.get("due_at"))
                        if due is None or due > cutoff:
                            continue
                        items.append(
                            {
                                "course": course["name"],
                                "course_id": course["id"],
                                "assignment_id": a.get("id"),
                                "name": a.get("name"),
                                "due_at": a.get("due_at"),
                                "points_possible": a.get("points_possible"),
                                "html_url": a.get("html_url"),
                            }
                        )
            items.sort(key=lambda x: _parse_dt(x["due_at"]) or _now())
            return _dump(items)
        except CanvasError as exc:
            return f"Canvas error: {exc}"

    @mcp.tool()
    def list_assignments(course_id: int, bucket: str | None = None) -> str:
        """List a course's assignments. bucket: upcoming|past|overdue|undated|future (optional)."""
        try:
            params = {"bucket": bucket} if bucket else None
            with _canvas() as c:
                return _dump(c.get_paginated(f"/courses/{course_id}/assignments", params=params))
        except CanvasError as exc:
            return f"Canvas error: {exc}"

    @mcp.tool()
    def get_assignment(course_id: int, assignment_id: int) -> str:
        """Full details for one Canvas assignment (description, due_at, points, submission types)."""
        try:
            with _canvas() as c:
                return _dump(c.get(f"/courses/{course_id}/assignments/{assignment_id}"))
        except CanvasError as exc:
            return f"Canvas error: {exc}"

    @mcp.tool()
    def list_announcements(course_id: int | None = None) -> str:
        """Recent Canvas announcements. If course_id is omitted, fetch across all active courses."""
        try:
            if course_id is not None:
                context_codes = [f"course_{course_id}"]
            else:
                context_codes = [f"course_{c['id']}" for c in _canvas_list_courses()]
            if not context_codes:
                return _dump([])
            with _canvas() as c:
                return _dump(
                    c.get_paginated(
                        "/announcements",
                        params={"context_codes[]": context_codes},
                    )
                )
        except CanvasError as exc:
            return f"Canvas error: {exc}"

    @mcp.tool()
    def calendar_events(start_date: str, end_date: str) -> str:
        """Canvas calendar events in a date range. Dates as YYYY-MM-DD."""
        try:
            context_codes = [f"course_{c['id']}" for c in _canvas_list_courses()]
            with _canvas() as c:
                return _dump(
                    c.get_paginated(
                        "/calendar_events",
                        params={
                            "start_date": start_date,
                            "end_date": end_date,
                            "context_codes[]": context_codes,
                        },
                    )
                )
        except CanvasError as exc:
            return f"Canvas error: {exc}"

    @mcp.tool()
    def course_grades(course_id: int) -> str:
        """Current score/grade for one Canvas course (self enrollment)."""
        try:
            with _canvas() as c:
                enrollments = c.get_paginated(
                    f"/courses/{course_id}/enrollments",
                    params={"user_id": "self"},
                )
            out = []
            for e in enrollments:
                if not isinstance(e, dict):
                    continue
                g = e.get("grades") or {}
                out.append(
                    {
                        "type": e.get("type"),
                        "current_score": g.get("current_score"),
                        "current_grade": g.get("current_grade"),
                        "final_score": g.get("final_score"),
                        "final_grade": g.get("final_grade"),
                    }
                )
            return _dump(out)
        except CanvasError as exc:
            return f"Canvas error: {exc}"

    # ===== Gradescope =====

    @mcp.tool()
    def gs_list_courses() -> str:
        """List the student's Gradescope courses."""
        try:
            with _gradescope() as g:
                return _dump(g.list_courses())
        except GradescopeError as exc:
            return f"Gradescope error: {exc}"

    @mcp.tool()
    def gs_list_assignments(course_id: str) -> str:
        """Gradescope assignments for a course with due dates and submission status."""
        try:
            with _gradescope() as g:
                return _dump(g.list_assignments(course_id))
        except GradescopeError as exc:
            return f"Gradescope error: {exc}"

    @mcp.tool()
    def gs_upcoming(days: int = 14) -> str:
        """Gradescope assignments due within `days` across all courses, sorted by due date."""
        try:
            cutoff = _now() + timedelta(days=days)
            items: list[dict[str, Any]] = []
            with _gradescope() as g:
                for course in g.list_courses():
                    try:
                        for a in g.list_assignments(course["id"]):
                            due = _parse_dt(a.get("due_at"))
                            if due is None or due > cutoff:
                                continue
                            items.append(
                                {
                                    "course": course.get("name") or course.get("short_name"),
                                    "course_id": course["id"],
                                    "name": a.get("name"),
                                    "due_at": a.get("due_at"),
                                    "status": a.get("status"),
                                }
                            )
                    except GradescopeError:
                        continue
            items.sort(key=lambda x: _parse_dt(x["due_at"]) or _now())
            return _dump(items)
        except GradescopeError as exc:
            return f"Gradescope error: {exc}"

    @mcp.tool()
    def gs_assignment(course_id: str, assignment_id: str) -> str:
        """Details + submission status + released score for one Gradescope assignment."""
        try:
            with _gradescope() as g:
                matches = [
                    a for a in g.list_assignments(course_id) if str(a.get("id")) == str(assignment_id)
                ]
            if not matches:
                return f"Gradescope: assignment {assignment_id} not found in course {course_id}."
            return _dump(matches[0])
        except GradescopeError as exc:
            return f"Gradescope error: {exc}"

    @mcp.tool()
    def gs_grades(course_id: str) -> str:
        """Released scores for a Gradescope course."""
        try:
            with _gradescope() as g:
                rows = g.list_assignments(course_id)
            return _dump(
                [
                    {"name": r.get("name"), "status": r.get("status"), "released_score": r.get("released_score")}
                    for r in rows
                ]
            )
        except GradescopeError as exc:
            return f"Gradescope error: {exc}"

    # ===== Unified =====

    @mcp.tool()
    def school_upcoming(days: int = 14) -> str:
        """Merged, due-date-sorted upcoming work from BOTH Canvas and Gradescope.

        Each item is tagged by source. Canvas works even if Gradescope auth isn't
        set up — Gradescope errors are reported in a 'gradescope_status' field
        rather than failing the whole call. This is the daily-briefing view.
        """
        merged: list[dict[str, Any]] = []
        cutoff = _now() + timedelta(days=days)
        canvas_status = "ok"
        gradescope_status = "ok"

        # Canvas
        try:
            courses = _canvas_list_courses()
            with _canvas() as c:
                for course in courses:
                    try:
                        assigns = c.get_paginated(
                            f"/courses/{course['id']}/assignments",
                            params={"bucket": "upcoming"},
                        )
                    except CanvasError:
                        continue
                    for a in assigns:
                        if not isinstance(a, dict):
                            continue
                        due = _parse_dt(a.get("due_at"))
                        if due is None or due > cutoff:
                            continue
                        merged.append(
                            {
                                "source": "canvas",
                                "course": course["name"],
                                "name": a.get("name"),
                                "due_at": a.get("due_at"),
                                "url": a.get("html_url"),
                                "status": None,
                            }
                        )
        except CanvasError as exc:
            canvas_status = f"error: {exc}"

        # Gradescope
        try:
            with _gradescope() as g:
                for course in g.list_courses():
                    try:
                        for a in g.list_assignments(course["id"]):
                            due = _parse_dt(a.get("due_at"))
                            if due is None or due > cutoff:
                                continue
                            merged.append(
                                {
                                    "source": "gradescope",
                                    "course": course.get("name") or course.get("short_name"),
                                    "name": a.get("name"),
                                    "due_at": a.get("due_at"),
                                    "url": course.get("url"),
                                    "status": a.get("status"),
                                }
                            )
                    except GradescopeError:
                        continue
        except GradescopeError as exc:
            gradescope_status = f"error: {exc}"

        merged.sort(key=lambda x: _parse_dt(x["due_at"]) or _now())
        return _dump(
            {
                "days": days,
                "canvas_status": canvas_status,
                "gradescope_status": gradescope_status,
                "count": len(merged),
                "items": merged,
            }
        )

    return mcp


# ---- self-test -------------------------------------------------------------


def selftest() -> int:
    print("== school-mcp self-test ==\n")
    ok = True

    print("[Canvas] base_url:", os.environ.get("CANVAS_BASE_URL") or "(unset)")
    try:
        with _canvas() as c:
            print(f"[Canvas] auth mode: {c.auth_mode}")
            who = c.whoami()
        print(f"[Canvas] authenticated as: {who.get('name')} <{who.get('primary_email', '?')}>")
        courses = _canvas_list_courses()
        print(f"[Canvas] {len(courses)} active course(s):")
        for course in courses:
            term = f" [{course['term']}]" if course.get("term") else ""
            print(f"   - {course['id']}: {course['name']}{term}")
    except CanvasError as exc:
        ok = False
        print(f"[Canvas] FAILED: {exc}")

    print()
    if any(os.environ.get(k) for k in ("GRADESCOPE_EMAIL", "GRADESCOPE_SESSION")):
        try:
            with _gradescope() as g:
                gs_courses = g.list_courses()
            print(f"[Gradescope] authenticated. {len(gs_courses)} course(s):")
            for course in gs_courses:
                print(f"   - {course['id']}: {course.get('short_name') or course.get('name')}")
        except GradescopeError as exc:
            print(f"[Gradescope] FAILED: {exc}")
    else:
        print("[Gradescope] not configured (skipping). Canvas alone is fine.")

    print("\n== done ==")
    return 0 if ok else 1


def main() -> None:
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    build_server().run()


if __name__ == "__main__":
    main()
