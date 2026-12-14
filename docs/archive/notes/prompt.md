# Task: Admin settings for student groups, timetable rules and the academic calendar

## Context

ChronoCampus is a university timetabling system:

- **Backend:** FastAPI, SQLAlchemy 2, SQL Server in production and SQLite in tests.
- **Frontend:** in `frontend/`.

Today almost every behaviour setting lives in `backend/app/core/config.py` (environment variables). Changing one needs server access and a restart. The supervisor wants admins to be able to configure these behaviours from the web interface.

Relevant existing code:

- `backend/app/accounts/distribution.py`: `distribute_students` sorts students alphabetically by surname and splits them into evenly sized subgroups.
- `backend/app/accounts/roster.py`:
  - `_plan_groups` and `import_roster` run the automatic split on CSV import.
  - `approve_enrollment`, `request_transfer` and `decide_transfers` cover manual approval and transfers.
- `backend/app/accounts/roster_api.py`: HTTP endpoints for the roster, enrollments and transfers.
- `backend/app/core/config.py`: `strict_student_groups` and `student_subgroup_max_size`.
- `backend/app/scheduling/`: the timetable generator (`solver.py`, `validation.py`, `template.py`) and `backend/app/calendar/rules.py`.
- `backend/app/db/models.py`: models, including `SmallGroup`, `CourseGroup`, `Term` and `Account`.
- `backend/app/observability/audit.py`: `record_audit` for the audit log.
- `lock_revision(db, ...)`: the global write lock. Every write endpoint in the roster code takes it. Never hash passwords or do other slow work while holding it.

## Goal

Add an admin **Settings** area, backed by the database, in three parts. Implement them in this order and finish each part, with its tests, before starting the next.

### 1. Student groups

- **Grouping mode:** `auto` (the current alphabetical split) or `manual`.
  - Replaces the `STRICT_STUDENT_GROUPS` behaviour. The environment variable stays as the fallback default.
- **Maximum subgroup size per course group:** falls back to `STUDENT_SUBGROUP_MAX_SIZE`.
- **Subgroup management:** create, rename and resize subgroups. A subgroup can be deleted only if it has no students and no class schedule uses it.
- **Moving students:** bulk endpoint `POST /student-roster/assignments` taking `[{account_id, small_group_id}]`. It must respect:
  - subgroup capacity;
  - the dean's course scope (`ensure_course_scope`);
  - the existing roster import lock (`roster_import_locked`).
- **Manual-mode import:** a CSV import stages students as unassigned instead of splitting them automatically.
- **"Auto-fill" action:** runs `distribute_students` once as a starting point that the admin can then adjust.
- **Transfer policy:** two toggles.
  - Students may request transfers: yes or no.
  - Transfers need dean approval, or are applied automatically when a seat is free.

### 2. Timetable rules

**Inspect `backend/app/scheduling/` before designing this part.** Expose only the rules the generator can honour, and report any rule that would need generator changes.

- Working days, and the number of class periods per day with each period's start and end time.
- Limits:
  - the most classes per day for a group;
  - the most classes per day for a teacher;
  - the longest allowed gap between classes.
- Teacher availability: the days or periods a teacher can't teach.
- Room rules: capacity, and which rooms suit which subjects (for example, computer labs).
- Rule priority: each rule is either **must** (hard constraint) or **try to** (soft constraint), if the generator supports this distinction.

### 3. Academic calendar

- Term start and end dates, holidays and exam weeks.
  - Reuse `Term` and `backend/app/calendar/rules.py` where possible.
- Week patterns: every week, every other week, or alternating odd/even weeks.

## Design requirements

- **Storage:** a `SystemSetting` table (key, typed JSON value, scope: global or course group, `updated_by`, `updated_at`). Use dedicated tables where a setting is relational, for example teacher availability or room suitability.
  - Add a migration in the project's existing style.
- **Validation:** every setting key has a typed, validated schema (Pydantic). Reject bad values with clear error codes, in the existing style (`"strict_student_groups_disabled"` and similar).
- **Fallback:** if no database value exists, use the current `config.py` value, so behaviour stays the same until an admin changes something.
- **Access:** only admins can read and change settings. Deans keep their current roster permissions, limited to their courses.
- **Audit:** every change calls `record_audit`, recording the old and new values.
- **Concurrency:** writes take `lock_revision`, as the existing roster endpoints do.
- **Stays out of the website:** secrets and infrastructure settings remain environment-only. These include:
  - database URLs, SMTP credentials and the metrics token;
  - `TRUSTED_PROXIES`;
  - worker, pool and solver resource limits.
- **Frontend:** a Settings page with tabs (Groups, Timetable rules, Calendar).
  - The Groups tab has a board with one column per subgroup plus an "Unassigned" column, capacity counters, and drag-and-drop or a dropdown to move students.
  - Warn before moving a student into a subgroup with a different class schedule.
  - Reuse the existing frontend components and styles. Add any text in every language the frontend supports.

## Testing

- **Backend:** pytest tests for every new endpoint. Cover:
  - permissions (admin, dean, student, logged out);
  - validation errors;
  - capacity limits and the course-scope limit;
  - manual versus auto import;
  - the environment-variable fallback;
  - audit entries.
- **Commands:** run the full backend suite and ruff through WSL:
  `wsl -e sh -c "cd /mnt/c/Users/user/Desktop/ChronoCampus/backend && .venv/bin/python -m pytest"`
- **Frontend:** run the frontend tests from WSL. Windows `npm test` fails because `node_modules` was installed from Linux.
- **Reporting:** don't claim tests passed if they couldn't run. Say what wasn't verified.

## Workflow rules

- Work on a new branch (for example `feature/admin-settings`), not on `main`.
- Leave the user's unrelated uncommitted changes alone and never commit them.
  - At the time of writing these were `README.md`, `compose.yaml`, `compose.mailpit.yaml`, `.env.example`, `backend/app/bootstrap_database.py`, `backend/tests/test_bootstrap_database.py` and `docs/chronocampus-defense-hy.pdf`. Run `git status` and check before committing.
- Commit only files that belong to this task.
- Don't push or open a pull request without the user's explicit approval.

## Done when

- Parts 1–3 are implemented, each with passing tests.
- With no settings saved, behaviour matches today's.
- An admin can switch grouping to manual, create subgroups, move students and change the maximum size from the web.
- Timetable generation respects the configured rules.
- There is a short summary of what was built, any timetable rules the generator couldn't support, and what wasn't verified.
