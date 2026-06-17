# Personal School MCP — Canvas + Gradescope (local, read-only)

A small, local-first [MCP](https://modelcontextprotocol.io) server that lets
Claude / Cowork read your full academic picture across **UChicago Canvas** and
**Gradescope**: courses, upcoming assignments with due dates, submission
status, grades, and announcements.

- **Read-only.** No submitting work, posting, or changing grades — query only.
- **Local-first.** stdio MCP server in Python using the official `mcp` SDK.
- **Portable.** Clean git repo. Setup on any machine (Windows now, MacBook
  later) = clone → install → fill `.env` → register with Claude.

Two modules in one server:

- **Module 1 — Canvas:** the clean official REST API v1 (token auth).
- **Module 2 — Gradescope:** no official API, so a session-based scraper.
  Inherently more fragile; degrades gracefully with clear errors and never
  blocks Canvas.

---

## Setup

```bash
git clone <this repo>
cd school-mcp
pip install -r requirements.txt
cp .env.example .env        # Windows PowerShell: copy .env.example .env
# then edit .env (see below)
```

### Canvas config (required)

- `CANVAS_BASE_URL` — your UChicago Canvas domain. Confirm it from the browser
  URL when you're logged into Canvas (likely `https://canvas.uchicago.edu`).
- Canvas auth — set **one** of:
  - `CANVAS_TOKEN` — a personal access token
    (**Account → Settings → Approved Integrations → "+ New Access Token"**).
    **UChicago has disabled student self-service tokens** (the button is greyed
    out with a "your administrators have limited your ability to generate a
    token" message), so this is usually only available if an admin makes one
    for you.
  - `CANVAS_SESSION` — **the fallback for the disabled-token case.** Reuse your
    logged-in browser session:
    1. Log into Canvas in your browser.
    2. Open DevTools (F12) → **Network** tab, then reload the page.
    3. Click any request to the Canvas domain → **Request Headers**.
    4. Copy the **entire** value of the `Cookie:` header (one long line) and
       paste it into `CANVAS_SESSION` in `.env`.

  The session cookie expires when you log out and after Canvas's idle timeout,
  so you'll re-copy it occasionally. The server detects an expired/invalid
  session and tells you to refresh it rather than returning garbage.

### Gradescope config (optional)

Gradescope has no public API, and the password lives in `.env`, so treat it as
sensitive. Pick **one** path:

- **Path A — email + password:** set `GRADESCOPE_EMAIL` and
  `GRADESCOPE_PASSWORD`.
- **Path B — session cookie:** if you sign into Gradescope through UChicago SSO
  ("School Credentials") there may be no standalone Gradescope password a script
  can use. Either set a direct password (Gradescope → Account → set/reset
  password) and use Path A, or export the `_gradescope_session` cookie from your
  browser while logged in and put its value in `GRADESCOPE_SESSION`.

The server detects an SSO-only / login-failure case and tells you which path to
take rather than failing silently.

---

## Verify before wiring into Claude

```bash
python server.py --selftest
```

This authenticates to Canvas and lists your active courses (and Gradescope
courses if configured), so you can confirm your token/credentials work first.

---

## Register with Claude Desktop / Cowork

Add an entry to your MCP config (Claude Desktop:
`claude_desktop_config.json` → `mcpServers`):

```json
{
  "mcpServers": {
    "school": {
      "command": "python",
      "args": ["C:\\Users\\Jonathan\\school-mcp\\server.py"]
    }
  }
}
```

Use the absolute path to `server.py` on the machine you're on. On macOS later
that'll look like `"/Users/you/school-mcp/server.py"`. If `python` isn't on
your PATH inside Claude, use the absolute path to the interpreter (e.g. a venv's
`python`).

Restart Claude after editing the config.

---

## Tools

### Canvas (read-only)
| Tool | Description |
|------|-------------|
| `list_courses()` | Active enrollments (id, name, term). |
| `list_todo()` | Canvas built-in to-do (upcoming/ungraded). |
| `upcoming_assignments(days=14)` | Assignments across active courses due within N days, sorted. |
| `list_assignments(course_id, bucket=None)` | Buckets: upcoming, past, overdue, undated, future. |
| `get_assignment(course_id, assignment_id)` | Full assignment details. |
| `list_announcements(course_id=None)` | Recent announcements; all active courses if no id. |
| `calendar_events(start_date, end_date)` | Calendar events in a date range (YYYY-MM-DD). |
| `course_grades(course_id)` | Current score/grade for a course. |

### Gradescope (read-only)
| Tool | Description |
|------|-------------|
| `gs_list_courses()` | Your Gradescope courses. |
| `gs_list_assignments(course_id)` | Assignments with due dates + submission status. |
| `gs_upcoming(days=14)` | Assignments due within N days across courses. |
| `gs_assignment(course_id, assignment_id)` | Details + submission status + released score. |
| `gs_grades(course_id)` | Released scores. |

### Unified
| Tool | Description |
|------|-------------|
| `school_upcoming(days=14)` | Merged, due-date-sorted upcoming work from **both** platforms, tagged by source. Canvas still returns even if Gradescope auth isn't set up. This is the daily-briefing view. |

---

## Notes & limitations

- **Secrets** (Canvas token, Gradescope password/session) live only in your
  local `.env`, which is gitignored. Nothing sensitive is committed.
- **Gradescope is fragile by nature.** It parses HTML; when Gradescope changes
  its markup, parsing may break and a tool will return a clear
  "Gradescope parsing failed — needs an update" error rather than wrong data.
  Canvas keeps working regardless.
- **Read-only by design.** There are no tools that submit, post, or modify
  anything.
