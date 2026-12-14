<div align="center">

# ChronoCampus

**University timetabling that builds the semester for you, and leaves the final say to people.**

ChronoCampus generates full-semester timetables with a constraint solver, lets administrators adjust them by hand, and publishes them to students, lecturers and deans.

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-TypeScript-61DAFB?logo=react&logoColor=black)
![SQL Server](https://img.shields.io/badge/SQL%20Server-CC2927?logo=microsoftsqlserver&logoColor=white)
![OR-Tools](https://img.shields.io/badge/OR--Tools-CP--SAT-4285F4?logo=google&logoColor=white)

</div>

---

## Highlights

- **Automatic generation.** Google OR-Tools CP-SAT places every lesson of the semester while respecting rooms, capacities, equipment, lecturer availability, student subgroups and alternating weeks.
- **People stay in control.** Pin lessons, move them by hand and regenerate around the pins. Every change runs the same hard-constraint check, and nothing reaches students until an administrator publishes.
- **Real academic calendars.** Teaching periods, holidays, one-time closures and make-up lessons. Full-time and part-time calendars are kept separate.
- **A view for each role.** Administrators plan and publish. Lecturers and students see their own week. Deans review drafts and send suggestions.
- **Three languages.** Armenian, Russian and English.
- **Works on a database outage.** Generation runs as a durable background job that recovers after a restart and keeps retrying while the database is unavailable.
- **Observable.** Structured logs, run history, an audit trail and an optional Prometheus and Grafana dashboard.

## Roles

| Role | What they do |
| --- | --- |
| **Administrator** | Manages people, groups, rooms and subjects. Sets up the semester, generates and edits drafts, and publishes timetables. |
| **Lecturer** | Sees their own published timetable, keeps private notes on lessons and sends feedback. |
| **Student** | Registers with a university email, sees their group's timetable and receives change notifications. |
| **Dean** | Reviews drafts and published timetables for their faculty and suggests changes for the administrator to apply. |

## How it works

```mermaid
flowchart LR
    UI[React app] -->|/api| API[FastAPI]
    API --> DB[(SQL Server)]
    API -->|queue a job| DB
    C[Generation coordinator] -->|claim job| DB
    C --> S[CP-SAT solver]
    W[Mail & maintenance worker] --> DB
```

The API, the generation coordinator and the mail worker are separate processes that share one SQL Server database. The job queue and the email outbox live in database tables, so Redis and a message broker aren't needed.

## Tech stack

| Layer | Tools |
| --- | --- |
| Frontend | React, TypeScript, Vite, Lucide icons |
| Backend | Python, FastAPI, SQLAlchemy 2, Alembic |
| Scheduling | Google OR-Tools (CP-SAT) |
| Database | Microsoft SQL Server (SQLite in tests) |
| Email | SMTP, with Mailpit for local testing |
| Operations | Docker Compose, GitHub Actions, Prometheus, Grafana |

## Getting started

**Requirements:** Python 3.11+, Node.js 20.19+ or 22.12+, a SQL Server instance and [Microsoft ODBC Driver 18](https://learn.microsoft.com/en-us/sql/connect/odbc/download-odbc-driver-for-sql-server).

### 1. Install

<details open>
<summary><b>Windows (PowerShell)</b></summary>

```powershell
python -m venv backend/.venv
backend/.venv/Scripts/python.exe -m pip install -e './backend[dev]'
Copy-Item backend/.env.example backend/.env
npm --prefix frontend ci
```

</details>

<details>
<summary><b>Linux</b></summary>

```bash
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install -e './backend[dev]'
cp backend/.env.example backend/.env
npm --prefix frontend ci
```

</details>

Edit `backend/.env` so it points at your SQL Server, using a separate development database such as `ChronoCampus_Development`.

### 2. Create the database and an administrator

```powershell
cd backend
.venv/Scripts/python.exe -m alembic upgrade head
.venv/Scripts/python.exe -m app.manage create-admin admin@your-university.example --name Administrator
cd ..
```

You'll be asked for a password, and you'll have to change it at first sign-in. On Linux, use `.venv/bin/python` instead.

### 3. Run

<details open>
<summary><b>Windows</b></summary>

```powershell
powershell -ExecutionPolicy Bypass -File scripts/local.ps1 init-mail-key
powershell -ExecutionPolicy Bypass -File scripts/local.ps1 start
```

`status` and `stop` work the same way.

</details>

<details>
<summary><b>Linux</b></summary>

```bash
backend/.venv/bin/python -m app.local_runtime init-mail-key
backend/.venv/bin/python -m app.local_runtime start
```

`status` and `stop` work the same way.

</details>

Open **http://localhost:3000**. The launcher starts the API, the generation coordinator, the mail worker and the frontend together. Interactive API documentation is at http://localhost:8000/docs.

To try sign-up and password-reset emails, use Docker Compose with Mailpit:

```bash
docker compose -f compose.yaml -f compose.mailpit.yaml up -d --build
```

Emails then arrive in the Mailpit inbox at http://localhost:8025.

## Demo data

All demo commands run from `backend` and only work on the `ChronoCampus_Development` database. Passwords are generated on your machine and saved to git-ignored `*-credentials.json` files in `backend/`. They're never printed or committed.

| Command | What you get |
| --- | --- |
| `python -m app.manage seed-demo` | A small demo university with two faculties, rooms, workloads and fictional users. |
| `python -m app.manage seed-demo-synthetic` | 840 fictional students, 26 lecturers and two published timetables for autumn 2026. Add `--inputs-only` to generate the timetables yourself, or `--copies N` to simulate a much larger university. |
| `python -m app.manage replace-demo-with-itte` | The ITTE institute's real groups (114 of its 130 have students) and 2,592 student accounts in place of the demo cohorts, with the demo curriculum moved onto them. |

See [demo data](docs/demo-data.md) for where each dataset comes from.

## A semester, step by step

1. **University:** add people, faculties, groups, rooms, equipment and subjects.
2. **Semester setup:** set the calendar, teaching periods and holidays, then enter each group's teaching load.
3. **Planner:** create a draft and generate it. Nothing is published yet.
4. **Review:** fix any missing hours, then move or pin lessons. Every change is checked against the hard constraints.
5. **Deans' suggestions:** deans compare the draft with the published timetable and send suggestions, and the administrator decides on each one.
6. **Publish:** students and lecturers see the new timetable, and private notes follow a lesson when it moves.

## Testing

```bash
# Backend (from backend/)
python -m pytest -q

# Frontend (from the repository root)
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

Backend tests run on SQLite and need no database server. Tests that need a real SQL Server are skipped unless you point them at a dedicated test database.

[GitHub Actions](.github/workflows/ci.yml) runs the backend tests on Ubuntu and Windows and the frontend checks on every pull request to `main`.

## Project structure

```text
backend/
  app/
    accounts/       sign-in, registration, sessions, password reset, permissions
    academics/      faculties, groups, rooms, subjects, workloads
    calendar/       dates, teaching weeks, holidays and time slots
    scheduling/     solver, validation, drafts and publication
    jobs/           durable job queue, generation coordinator, mail worker
    observability/  logs, metrics, audit trail
    notes/, feedback/
  alembic/          database migrations
  tests/
frontend/
  src/system/       the application interface
  tests/
monitoring/         optional Prometheus and Grafana setup
scripts/local.ps1   Windows launcher
docs/               further documentation
```

## Documentation

| Guide | Covers |
| --- | --- |
| [Architecture](docs/architecture.md) | How generation, storage, security and the processes fit together |
| [Developer guide](docs/developer-guide.md) (RU) | Where the code lives and how to extend and test a feature |
| [Timetabling rules](docs/requirements.md) (RU) | The university's agreed rules |
| [Local runtime](docs/local-runtime.md) (RU) | Starting and stopping processes and recovering jobs |
| [Diagnostics](docs/observability.md) (RU) | Finding errors, run history and the monitoring setup |
| [Password recovery](docs/password-recovery.md) | Registration and reset emails over SMTP |
| [Demo data](docs/demo-data.md) | Where each demo dataset comes from |

Development notes, the original project brief and its CSV dataset are kept in the [archive](docs/archive/README.md).

## Deploying

This is a local demonstration setup, not a production deployment. To host it, build the frontend and serve it and `/api` from one HTTPS address, then set `FRONTEND_URL`, `CORS_ORIGINS` and `COOKIE_SECURE=true`, and configure your university's email domains and SMTP sender.
