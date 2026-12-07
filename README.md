# ChronoCampus

Active team repository: [nemsime/ChronoCampus](https://github.com/nemsime/ChronoCampus). The [previous repository](https://github.com/qaneee/ChronoCampus) retains the earlier pull requests and discussions; its Git history and branches were copied without rewriting commits. Existing working copies can retain it as `upstream` and use the active repository as `origin`.

University timetable generation with manual corrections and explicit publication. React/TypeScript, FastAPI, SQL Server, SQLAlchemy/Alembic, and OR-Tools CP-SAT.

Includes local accounts and roles, administrative catalogs, configurable calendars, semester workloads, automatic generation, pins, conflict checking, publication, personal dated notes, and private feedback. Interface languages: Russian, Armenian, English. Full-time and part-time calendars are independent.

Roles are administrator, lecturer, student and dean. Deans review published timetables and drafts within an optional faculty scope and submit non-binding suggestions. Administrators triage and apply changes manually. All roles have a shared weekly grid alongside the list view. Before starting the updated backend, apply Alembic migrations through `head`.

## Documentation for the team

| Document | Start here when you need to… |
| --- | --- |
| [Developer guide / Руководство разработчика](docs/developer-guide.md) | Find the active code, understand the data flow, and safely extend or test a feature. |
| [nemsime contribution / Вклад в этот этап](docs/contributions.md) | Distinguish the starting project from this delivery and find the corresponding commits. |
| [University rules](docs/requirements.md) | Check confirmed requirements and facts still awaiting university confirmation. |
| [Architecture](docs/architecture.md) | Understand generation, persistence, security, and operational boundaries. |
| [Local runtime / Локальный запуск](docs/local-runtime.md) | Start/stop all processes, recover jobs, and manage local mail keys. |
| [Diagnostics / Диагностика](docs/observability.md) | Find errors, inspect generation history and audit, and configure optional Grafana/Prometheus. |
| [Demo data provenance](docs/demo-data.md) | Understand which data came from Word structure and which are fictional. |
| [Verification record](docs/verification.md) | Find actual test results, acceptance evidence, and remaining limitations. |
| [Production readiness](docs/production-readiness.md) | See the remaining work and acceptance checks for a real university rollout. |
| [Full manual checking guide](docs/manual-checking-guide.md) | Prepare test data and check every current feature, permissions, publication, recovery, and mobile/language behavior. |
| [Manual merge checklist](docs/manual-merge-check.md) | Recheck the fixes and end-to-end behavior before merging. |
| [Contribution workflow](skills/repo-workflow/SKILL.md) | Work on a branch, verify integration, and prepare authorized remote publication. |

[Preview.md](docs/Preview.md) is the historical review from 22 October 2026, before the modular implementation; use the documents above for the current system.

## Run locally on Windows or Linux

Requirements: Python 3.11+, Node.js 20.19+ or 22.12+, access to SQL Server, and [Microsoft ODBC Driver 18](https://learn.microsoft.com/en-us/sql/connect/odbc/download-odbc-driver-for-sql-server). On Linux, install the driver and unixODBC using Microsoft's [Linux installation instructions](https://learn.microsoft.com/en-us/sql/connect/odbc/linux-mac/installing-the-microsoft-odbc-driver-for-sql-server).

### Windows

From the repository root in PowerShell:

```powershell
python -m venv backend/.venv
backend/.venv/Scripts/python.exe -m pip install -e './backend[dev]'
Copy-Item backend/.env.example backend/.env
npm --prefix frontend ci
```

Configure `backend/.env`. Use an isolated database such as `ChronoCampus_Development`. For an existing database, back it up and restore a development copy before migrations. For a fresh installation, create an empty database. The migration account needs schema modification permissions; the running application needs SELECT/INSERT/UPDATE/DELETE on its tables. Keep credentials out of Git.

`backend/db/ChronoCampus.sql` is an archived destructive bootstrap script. **Do not use it to upgrade retained data.** Alembic now owns incremental schema changes. Legacy catalogs are preserved; prototype user records do not automatically acquire application roles.

```powershell
Set-Location backend
.venv/Scripts/python.exe -m alembic upgrade head
.venv/Scripts/python.exe -m app.manage create-admin admin@your-university.example --name Administrator
Set-Location ..
powershell -ExecutionPolicy Bypass -File scripts/local.ps1 init-mail-key
powershell -ExecutionPolicy Bypass -File scripts/local.ps1 start
```

Enter the administrator password at the hidden prompt; it must be changed at first login. The launcher starts one API, one generation coordinator, one mail/maintenance worker and Vite. The coordinator creates at most one temporary solver process. SQL Server stores the durable queue; Redis and Docker are not required. Use the same script to inspect or stop only these owned processes:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/local.ps1 status
powershell -ExecutionPolicy Bypass -File scripts/local.ps1 stop
```

### Linux

Install Python, Node.js, unixODBC, and Microsoft ODBC Driver 18 for your distribution, then from the repository root:

```bash
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install -e './backend[dev]'
cp backend/.env.example backend/.env
npm --prefix frontend ci
```

Configure `backend/.env` with a reachable SQL Server connection. Apply migrations and create the administrator:

```bash
cd backend
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m app.manage create-admin admin@your-university.example --name Administrator
cd ..
backend/.venv/bin/python -m app.local_runtime init-mail-key
backend/.venv/bin/python -m app.local_runtime start
```

The Linux launcher starts and supervises the API, generation coordinator, mail/maintenance worker, and Vite. Check or stop the owned process group with:

```bash
backend/.venv/bin/python -m app.local_runtime status
backend/.venv/bin/python -m app.local_runtime stop
```

Logs and state are in `.runtime/`. Open [ChronoCampus](http://localhost:3000). Vite forwards `/api` to port 8000. `frontend/.env.example` documents the server-only `API_PROXY_TARGET` setting. Use a consistent browser hostname. [API documentation](http://localhost:8000/docs) describes endpoints; `/api/health` checks the process, `/api/ready` checks database connectivity and the required schema.

## Demonstration data

After migrations, from `backend`:

```powershell
.venv/Scripts/python.exe -m app.manage seed-demo
```

The command accepts only `ChronoCampus_Development`. Repeated runs reuse its named records and regenerate passwords for all seeded demo accounts, invalidating their previous passwords and sessions. It creates two faculties with several majors, four full-time cohorts and one part-time cohort, nested student groups, rooms, equipment, workloads, and fictional users. Current random passwords are stored in ignored `backend/.demo-credentials.json`; they are not printed or committed. Administrator: `admin.demo@example.invalid`. University-wide dean: `dean.demo@example.invalid`; first-faculty dean: `dean.faculty1.demo@example.invalid`.

For an older demo database that already has groups and timetables, run
`python -m app.manage seed-demo-deans` from `backend` to add only the missing dean
accounts. This preserves existing passwords, sessions, drafts and published
schedules. The faculty dean can review `DEMO-1-26`, `DEMO-2-26` and `DEMO-5-26`;
the university dean can review all faculties. Open **Timetables**, choose an
existing version and group, then select a lesson to try a suggestion. Both dean
passwords are in the same ignored credentials file.

Demo teaching dates and academic-hour settings are illustrative. Real university calendars remain unconfirmed until an administrator enters the missing facts. See [data provenance](docs/demo-data.md).

### Armenian synthetic timetable dataset

Run these commands from **backend** on each team member's machine with the
local **ChronoCampus_Development** database configured.

Windows (PowerShell)

```powershell
.venv/Scripts/python.exe -m alembic upgrade head
.venv/Scripts/python.exe -m app.manage seed-demo-synthetic
```

Linux

```bash
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m app.manage seed-demo-synthetic
```

Sign in to the local app as **synthetic-admin-523@example.invalid**. Use the
password from that machine's ignored **backend/.synthetic-demo-credentials.json**.
Every installation gets the same 840 fictional Armenian-named students,
26 lecturers, two deans, and two administrators. The demo has 13 cohorts,
23 rooms, and two published timetables spanning 17 teaching weeks from
1 September through 25 December 2026, including the partial week of
1–4 September. Of the 2,599 dated lesson entries, 19
are cancelled for Independence Day on 21 September. The notification bell
shows these cancellations and the hours require no makeup.
[Armenian law on holidays and remembrance days](https://www.arlis.am/hy/acts/233309)

Passwords are generated locally. Rerunning the seed on an older demo adds
the partial week and corrects the placeholder October holiday. The existing
demo lesson dates, times, and passwords are preserved. If the old demo term
has custom schedules, the seed reports a conflict before committing the
calendar changes.

Physical Education is a whole-cohort class for years 1 and 2, with two
distinct weekdays per teaching week and no assigned lecturer or room.
Practicals and labs use independent student groups, share a lecturer for the
same subject and cohort, and are spread across teaching days.

To test generation from scratch, use **seed-demo-synthetic --inputs-only**
on a fresh development database. In **Planner**, create and generate a draft
for **Synthetic autumn 2026 · present** and another for
**Synthetic autumn 2026 · remote**. The default seed imports the fixed
publication so that each member's localhost starts with identical placements.
Changes made after seeding stay in that member's local database.

To try a larger university, add **--copies N** (for example
`seed-demo-synthetic --inputs-only --copies 8`). Copies 2…N are independent
campuses with their own faculties (code suffix **-C2**, **-C3**, …), building,
rooms, lecturers, cohorts and workloads; the calendar, subjects and equipment
are shared. Copies have no published timetable: generate them in **Planner**,
either all cohorts at once or one faculty per draft. Their student accounts are
created only with **--copy-students**, because hashing thousands of passwords
takes minutes and students do not affect planning. Measured generation times
for up to 32 copies are in [architecture](docs/architecture.md#large-campuses).

## Prepare and publish a semester

1. In **University**, manage People, Academic structure, Rooms & equipment and Subjects through their searchable tabs.
2. In **Semester setup**, choose a semester. Under **Calendar & dates**, configure its calendar, semester boundaries and explicit **teaching periods**. Exam months remain inside semester boundaries but outside teaching periods. Confirm hours per lesson and teaching-week count. Shared calendar edits affect every linked semester.
3. Under **Teaching load**, enter subject, cohort/subgroup, lecturer, lesson type, semester hours, assessment and equipment. Use **Availability & exceptions** for unavailable intervals, preferences and allowed extra slots. Semester-specific rows are scoped to the selected semester; shared availability shows overlapping intervals.
4. In **Planner**, choose **Create draft** and follow Semester → Groups → Review → Generate. Review the selected scope and input totals; solver method and seed are under advanced settings. The saved draft opens on its timetable with a compact result summary. Generation does not publish.
5. Use **Review issues** for missing hours and unresolved lessons. Move or pin lessons; each change runs the same hard-constraint validation. Advanced generation settings allow regeneration, retaining pins. A change to the draft or to its inputs invalidates a running result instead of overwriting newer work; unrelated catalog edits and publications do not. A finished run can still leave a partial timetable.
6. A dean can inspect the draft in **Timetables**, compare it with the current publication, and submit suggestions. In **Suggestions**, the administrator can check feasibility, accept or reject, apply an accepted change manually in Planner, and link the implemented version. Suggestions never edit the timetable themselves.
7. Publish a complete valid draft. Students and lecturers see their latest published schedule. Create a new draft for subsequent changes. Personal notes follow the same lesson occurrence when it moves.

Holiday cancellations count separately from delivered hours and need no makeup, even when a closure later covers the same date. Lessons removed by a closure must be made up; a Physical Education makeup may be a third PE lesson in its week, but never a second one on the same day. Emergency cancellations require an explicitly permitted extra slot on the original date. Permission never overrides room, teacher, or student conflicts.

## Recovery and deployment

See [SMTP password recovery and Mailpit setup](docs/password-recovery.md) for the
current reset contract, migration approval requirement, and test commands.

Students can choose **Create account** on the sign-in screen, enter their name and
university email, and follow an emailed verification link to choose a separate
ChronoCampus password (12–256 characters). Only explicitly configured
`UNIVERSITY_EMAIL_DOMAINS` are accepted; the example configuration includes
`polytechnic.am` and the fictional demo domain `example.invalid`. No Microsoft app
registration is needed for this email-based flow. Existing provisioned accounts
keep their access after migration `0005_email_registration`.

New accounts cannot sign in until verification succeeds. Registration always
creates a student; the registration form lets students select an academic group.
Administrators can correct group assignments in **University → People**.
The address format alone does not establish a group or grant staff privileges.
Expired verification links can be replaced by submitting **Create account** again.
Existing users can choose **Forgot password?** to receive a single-use reset link.
Verification links expire after `RESET_MINUTES`; password-reset links expire after
30 minutes. Both are consumed only on successful form submission. Registration links cannot reset an existing account's password.

For a local demonstration, initialize the mail key, apply migrations, and run
`docker compose -f compose.yaml -f compose.mailpit.yaml up -d --build`.
Verification and password-reset emails appear at `http://localhost:8025`.
Open a verification link or `/reset-password?token=...` reset link from that inbox.
Invented addresses do not create university mailboxes. The legacy `MAIL_MODE=file`
option captures registration verification only; password reset requires SMTP.

Configure actual university domains in `UNIVERSITY_EMAIL_DOMAINS`. Local `MAIL_MODE=file` writes messages to ignored `backend/.mail` and sends no email. Reset delivery requires `MAIL_MODE=smtp`, an authorized SMTP sender, and the environment settings in the SMTP guide. Local Mailpit captures reset emails at `http://localhost:8025`. Reset links expire after 30 minutes, are single-use, and change passwords only after form submission. Administrators can issue a temporary password requiring a change.

For hosting, build the frontend and serve it with `/api` behind one HTTPS origin; set `FRONTEND_URL`, `CORS_ORIGINS`, and `COOKIE_SECURE=true`. Local HTTP configuration is for development. Microsoft SSO is outside this version.

The local launcher supports native Windows and Linux. Use `compose.mailpit.yaml` with the root Compose file for the local SMTP inbox and durable workers. SQL Server is configured separately; this is a local demo setup, not a production deployment. Optional monitoring has its own Compose file and is independent of the local launcher.

## Verification

[GitHub Actions CI](.github/workflows/ci.yml) checks backend tests/static analysis on Ubuntu and Windows, plus frontend tests/types/build, for pull requests to `main` and pushes to `main`. The aggregate check is named **CI**. Successful `main` runs produce a [local delivery bundle](docs/delivery.md); they do not deploy or update your computer. See [CI setup, repository migration, main protection, and coverage limits](docs/ci.md).

From `backend`:

```powershell
.venv/Scripts/python.exe -m pytest tests -q
```

From the repository root:

```powershell
npm --prefix frontend run typecheck
npm --prefix frontend run build
git diff --check
```

Default tests isolate database state with SQLite. The opt-in concurrency test uses real SQL Server: create and migrate an isolated `ChronoCampus_MigrationTest_YYYYMMDD` database and set `CHRONOCAMPUS_TEST_DATABASE` to that name when running pytest. It writes disposable fixtures only there and verifies that concurrent conflicting publications cannot both succeed.

Durable-job SQL tests additionally accept `CHRONOCAMPUS_QUEUE_TEST_DATABASES`: a JSON array of two separately created and migrated test database names, one with `READ_COMMITTED_SNAPSHOT OFF` and one with it `ON`. Names must match `ChronoCampus_RuntimeTest_(OFF|ON)_YYYYMMDD_HHMMSS_xxxxxx`, where the last six characters are lowercase hexadecimal. The tests use the configured local SQL credentials with only the database name replaced; never point them at retained development data. They verify concurrent claims, expired-owner fencing, preparation heartbeats, restart recovery and coordinator hard death. Windows Job Object tests run on Windows; Linux launcher/process-group tests run on Linux. SQL tests skip unless explicitly configured.

Live acceptance: administrator login, generation and publication, student/lecturer schedules, note retention after a move, feedback replies/statuses/privacy, all three languages, desktop and mobile. Check partial-publication rejection and prohibited moves. See [verification evidence and limits](docs/verification.md).

## Code map

- `backend/app/accounts`: authentication, sessions, password recovery, permissions.
- `backend/app/academics`: catalogs and workloads.
- `backend/app/calendar`: shared date, parity, slot, and audience rules.
- `backend/app/scheduling`: snapshots, solvers, independent validator, drafts, jobs, publication.
- `backend/app/jobs`: durable SQL queue, generation coordinator/solver isolation, encrypted mail delivery and bounded maintenance.
- `backend/app/local_runtime.py`, `scripts/local.ps1`: owned Windows process tree and local start/status/stop.
- `backend/app/observability`: safe JSON logs, request IDs, metrics, transactional audit and run progress; `monitoring/`: optional Grafana/Prometheus.
- `backend/app/notes`, `feedback`: private user data.
- `backend/app/db`: models, transactions, revision lock; `backend/alembic`: migrations.
- `frontend/src/system`: active interface through `App.tsx`. Earlier prototype components outside this import graph are retained as reference and are not mounted.
- [Requirements](docs/requirements.md), [architecture](docs/architecture.md), [Git workflow](skills/repo-workflow/SKILL.md).

Original Word timetable samples are described in [source documents](docs/source-documents.md).
