# Architecture and operational boundaries

A modular monolith with separate execution processes: one FastAPI API, one generation coordinator, one mail/maintenance worker, one SQL Server database, and a React client. The coordinator starts at most one temporary CPU solver process. A durable SQL queue connects the API and workers. The local launcher supports native Windows and Linux; Redis and cloud deployment are not required. See [local operation](local-runtime.md).

## Generation

1. A draft selects a term and cohorts. Workload components materialize stable occurrence IDs, independent of date, room, and version.
2. The API atomically enqueues intent, draft revision, algorithm, seed and an idempotency key. The worker captures the immutable snapshot on the first claim, including published occupancy outside the selection. A queued request therefore uses the data available when execution starts; retries reuse the first snapshot while its revisions remain valid.
3. Candidate construction applies shared calendar and hard constraints. Weekly and alternating patterns link dates; pins and emergency exceptions retain their own placements. A series member whose week lacks one of the series' weekdays (a partial first week, a holiday under the strict policy, a closure) follows the pattern when it can and otherwise takes any slot of its own week, so one short week never removes a weekday from the whole series.
4. A constrained-first greedy pass and bounded local improvements construct an incumbent. CP-SAT searches candidate choices with room, lecturer, and student-segment exclusivity. Objective phases preserve the best achieved higher-priority value. A feasible time-limited result is not advertised as globally optimal.
5. An independent validator checks the result and exact hours. A job writes only if the draft revision and the solver inputs still match; otherwise it becomes stale and preserves newer work. When the global data revision has advanced, the snapshot is rebuilt and compared by `comparison_hash`, so edits and publications that do not touch this draft's inputs no longer discard the run.
6. Publication validates again under the database revision lock, then atomically updates cohort publication pointers. Concurrent conflicting publication is rejected.

CP-SAT keeps intersecting resource and subgroup constraints explicit. Greedy/local search provides a fast incumbent and comparison baseline, but cannot reliably recover from difficult global choices. Both use the same candidates and validator. OR-Tools solves our university model rather than defining its rules.

### Large campuses

Cost grows with lessons × candidate rooms, so the solver bounds each factor rather than the campus:

- **Indexed checks.** Validation and candidate construction look up availability rules, published lessons and conflicts by date and resource instead of scanning every row, and evaluate date/slot rules once per pair rather than once per room. Greedy construction keeps an incremental occupancy index (`Occupancy`). These are exact: on the demo inputs candidates, greedy choices, metrics and validation reports are identical to the previous implementation.
- **Room cap.** Each workload keeps at most `ROOM_CANDIDATE_LIMIT` (16) suitable rooms: no specialist room it does not need, smallest adequate capacity, and among interchangeable rooms the least requested so far. No current demo workload has more than 14 suitable rooms, so today's inputs are unaffected. A capped workload the greedy construction cannot place gets every suitable room back before the search (`room_candidates.widened_workloads` in the result).
- **Neighbourhood search.** Inputs above `CP_CANDIDATE_LIMIT` (250,000 candidates) are not solved as one CP-SAT model, whose peak memory (about 2.7 KB per candidate) would exceed `SOLVER_MEMORY_MB`. The greedy timetable is improved one or two cohorts at a time: their lessons are re-optimised with the usual CP-SAT phases while all other lessons stay fixed as occupied rooms, lecturers and audiences. A neighbourhood result is kept only if the whole-campus score (coverage, cohort windows, balance, preferences) does not get worse, so hard constraints and priorities are unchanged. The most windowed cohorts are visited first; a longer term `search_seconds` lets more cohorts be revisited.

`python -m scripts.scale_benchmark --scale 1 2 4 8 16` (from `backend`) seeds k copies of the synthetic campus into in-memory SQLite, exactly as `manage seed-demo-synthetic --copies k` does in the development database, builds the present-form snapshot and reports time, peak memory, unplaced lessons, validation issues and cohort windows for each size. Measured with a 60-second search budget (one container, December 2026):

| Scale | Students | Lessons | Rooms | Snapshot | Preparation | Total | Peak memory | Unplaced / issues | Cohort windows |
|---|---|---|---|---|---|---|---|---|---|
| ×1 | 614 | 1,600 | 23 | 0.3 s | 1.2 s | 53 s | 1.12 GB | 0 / 0 | 31 |
| ×2 | 1,228 | 3,200 | 46 | 0.3 s | 4.7 s | 65 s | 0.58 GB | 0 / 0 | 62 |
| ×4 | 2,456 | 6,400 | 92 | 0.7 s | 9.2 s | 70 s | 0.77 GB | 0 / 0 | 0 |
| ×8 | 4,912 | 12,800 | 184 | 0.8 s | 22 s | 83 s | 1.14 GB | 0 / 0 | 0 |
| ×16 | 9,824 | 25,600 | 368 | 1.4 s | 47 s | 109 s | 1.88 GB | 0 / 0 | 0 |
| ×32 | 19,648 | 51,200 | 736 | 3.0 s | 97 s | 161 s | 3.28 GB | 0 / 0 | 0 |

Before these changes ×2 returned only the heuristic fallback and ×4 did not finish in 15 minutes. Peak memory here also includes the seeded database objects of the benchmark process; the production solver child receives only the JSON snapshot. Up to ×16 fits the default `SOLVER_MEMORY_MB` (2048) and deadline. ×32 exceeds the memory cap: raise `SOLVER_MEMORY_MB` to about 4096, or generate one faculty per draft, since cohorts in separate drafts still see each other's published lessons as occupied resources.

The stored seed, snapshot, dependency versions, single solver worker, and hash support replay. Exact optimization results under a wall-clock cutoff may vary with machine load. Search budget excludes candidate preparation; both durations are reported. A complete solution may still violate soft preferences.

## Persistence

SQLAlchemy maps retained legacy catalogs and new tables. Alembic 0001 is additive with frozen table definitions; 0002 adds emergency disruptions and quality settings and removes the legacy fixed degree-duration constraint. Migrations were exercised against a restored legacy database and an empty SQL Server database. Destructive downgrade is refused; restore a backup instead.

Catalog writes, publication, and draft writes share a revision row lock. Catalog changes and publication advance the global data revision and invalidate older generation snapshots. Creating a draft, applying a generation result, moving/pinning a lesson, and recording an emergency cancellation do not advance that global revision: unpublished drafts do not change other drafts' constraints. Updates to an existing draft advance its own revision, preventing an older generation from overwriting manual edits. Authentication, notes, and feedback do not invalidate generation inputs. Published assignments are immutable; corrections require a new draft.

Workload changes are rejected once occurrences exist, preserving note and historical identity. Editing an already materialized curriculum requires a future revision/mapping workflow; the current version supports new semesters and their workloads. Catalog availability changes can expose conflicts in an existing publication: the administrator must create a corrected draft. The old publication stays visible until replacement, and the planner reports validity against current rules.

## Accounts and operations

Roles and student/lecturer membership are enforced server-side. Passwords use salted PBKDF2-SHA256; session and reset secrets are stored hashed. Cookies are HttpOnly and SameSite=Lax; authenticated writes require a CSRF token and allowed origin. Password changes/reset revoke sessions. Temporary credentials restrict access until changed.

Email registration accepts configured university domains and creates unverified
student accounts without group membership. A verification link lets the mailbox
owner choose the initial password; registration never installs a requester-chosen
password before ownership is established. Verification and reset tokens have
separate purposes and share the encrypted outbox. Completing verification consumes
all outstanding account tokens. Unverified accounts cannot sign in or use a
session, and administrators continue to control roles and academic groups.
Migration 0005 preserves existing provisioned accounts and outstanding reset links.

Reset requests return the same response for known and unknown addresses. Tokens expire and are consumed only on successful password submission. Token creation and an encrypted mail outbox entry commit together. A separate I/O worker delivers mail with bounded retries, expiry/account checks and a stable Message-ID; ciphertext is removed after delivery or terminal failure. Fernet keys live outside Git and SQL. A crash after SMTP acceptance can cause a duplicate message containing the same single-use link. Local file-mail tests do not verify university SMTP delivery.

API restarts do not interrupt worker ownership. Claims have database-time leases, attempt numbers and increasing fencing tokens; expired owners cannot apply a result. Recovery schedules bounded retries or releases the draft guard atomically with a terminal state. Cancellation retains that guard until the solver stops or its ownership expires. Final result application, validation, draft revision, run status and guard release share one transaction. Admission is limited to four active generation jobs by default; a SQL gate enforces one running generation even if two coordinators are accidentally started.

The CPU child receives bounded JSON frames and a minimal environment without database/mail credentials. Windows Job Objects stop it on coordinator death; Linux uses a parent-death hook and process groups. Each solver attempt has a memory cap and hard deadline. A process that cannot reap its child must stop instead of claiming more work. Lease fencing protects database state; it does not promise exactly-once SMTP delivery or zero delay after a computer crash.

## Interface

Active entry path: `main.tsx → App.tsx → system/Application.tsx`. Catalog schemas describe forms; server validation is authoritative. Personal schedules use SQL authorization predicates, date windows of at most 31 days and keyset pages of at most 500 lessons. Facets cover the authorized publication independently of the current page. Session, account membership and content revision are checked again after materialization; stale cursors are rejected. Private responses use no-store. No application cache is added: bounded joined queries remove the former per-lesson read overhead without introducing cache invalidation risks. Notes remain in native dialogs. Localization covers interface controls and rule messages; entered subject/faculty names remain as entered.

The running application obtains account and timetable data from the API. Database credentials and demo password files stay out of the frontend bundle.

## Dean review and suggestions

`accounts/roles.py` centralizes the four roles and the admin/dean review capability. Only administrators provision dean accounts. Nullable `User.faculty_id` means university-wide access when absent and faculty scope when set; non-deans cannot retain that field. Student membership remains student-only. Dean administration/diagnostics access is denied, including the client-error collector; support remains available.

Read-only `/api/dean/versions` endpoints project version summaries without generation internals. The shared scheduling SQL predicate enforces faculty scope for lessons and facets; out-of-scope versions return 404. Published reads still join `PublishedGroupSchedule`; explicit version reads use the selected version and term, including drafts. Keyset cursors bind the role, faculty, global revision, filters, version ID and draft revision. Read endpoints revalidate account/session scope after materialization and use `Cache-Control: private, no-store`. The diff compares occurrence IDs with the selected base or current cohort publication, with bounded result pages.

Migration `0007_dean_suggestions` adds the account faculty FK and the suggestion/comment tables using frozen additive DDL. Suggestion writes share the revision lock with `changed=False`; they never change assignments, occurrences, publication pointers, generation inputs, or draft revisions. Administrators explicitly accept/reject with an expected status, apply accepted proposals manually in a draft, and link an implemented version. A dry run shares candidate validation with manual moves and performs no writes. Audit entries contain operational IDs/statuses only; titles, bodies, comments and decision notes are excluded. Faculty changes are rechecked before returning a dean's own historical suggestions.

The shared `WeekGrid` renders server calendar metadata from facets or frozen draft configuration, retaining occupied extra slots. It supports grid/list views, keyboard navigation and a print stylesheet. Personal note authorization now checks the selected published occurrence with one bounded joined query that also retrieves the existing note, rather than loading every published assignment.
