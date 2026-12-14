# Verification

## Dean demo, authentication and visual refresh — 15 November 2026

Applied the requested sage `#EEF1EA`, forest text `#1F2D26`, terracotta `#B84A24`
and peach `#F6DCCB`, locally hosted Bricolage Grotesque/Inter, and pill buttons.
Top and side navigation use neutral warm white surfaces. Authentication now has
one centered card and a compact brand/language header; the split illustration
column was removed. Successful auth submissions reset their forms, switching
modes remounts fresh fields, and entry fields opt out of automatic restoration.
Failed submissions retain their input for correction.

Schedules default to a chronological vertical timeline with dots; Grid remains
available and an explicit choice is remembered with a new view preference key.
Timeline sorting does not mutate server rows, and secondary planner filters stay
collapsed. Existing note, edit and suggestion actions remain attached to lessons.

- TypeScript and the production build passed. All frontend suites passed:
  **26 tests** (9 dean, 9 admin workspace, 8 timetable/timeline).
- Full backend suite in the development container passed: **222 passed,
  22 skipped**, with the existing Starlette/httpx deprecation warning. Skips are
  platform-specific and opt-in isolated SQL Server acceptance tests. Ruff
  correctness and Git whitespace checks passed. No migration or schema change.
- Actual React browser fixtures passed **25 assertions at desktop and 25 at
  360px**: fresh registration/recovery/login fields, retained failed input,
  login/logout/login, centered card without a side panel, RU/HY/EN auth fit,
  font loading, exact palette, pill buttons, timeline order/dots, lecturer scope,
  grid switching and Armenian schedule fit. Browser profiles and screenshots
  stay ignored under `.runtime/dean-demo-refresh/`. These are isolated API
  fixtures, not a claim about browser extensions or password-manager behavior.
- The existing admin wizard/browser fixture was rechecked with the new styles;
  it still searches tables, scopes semester inputs, generates one fixture draft,
  opens its timetable and explicitly reviews issues without publishing.
- Added `seed-demo-deans` for older demo databases. On the live isolated
  `ChronoCampus_Development`, it added the two missing demo deans while preserving
  **20 existing accounts**, their password hashes and sessions, **6 versions**
  and **1,158 assignments**. No generation, publication or academic data change.
  The repeat-run regression verifies credentials, scopes, schedules and shared
  revision preservation; other database names are rejected.
- Live API login/read/logout checks passed for both new deans: the university
  dean saw 6 versions and 57 lessons in the sample week; the FIA dean saw 5
  versions, 42 lessons and only `DEMO-1-26`, `DEMO-2-26`, `DEMO-5-26` groups.
  Both were denied administrator catalogs (403). Passwords are saved only in
  ignored `backend/.demo-credentials.json`. Live Vite checks returned 200 for
  the single-card source, both fonts and the proxied API readiness endpoint.

## Guided admin workspace — 15 November 2026

Implemented the agreed navigation and workflow: Support stays a normal menu item
without its promotional box; University and Semester setup replace Data & rules.
University has four searchable areas and Semester setup has three. Every existing
catalog resource remains reachable. Semester-specific tables are scoped to the
selected semester, while shared calendars and overlapping availability are
identified explicitly. Existing CRUD schemas and server authorization remain in
force; old internal `catalogs` links redirect to University for administrators.

The new draft wizard follows Semester → Groups → Review → Generate, preselects
the semester when opened from setup, filters compatible groups, and reviews real
workload/hour totals. Advanced solver settings stay available under a disclosure.
Generation opens the saved draft's timetable with a compact status/scope/hour
summary. Review issues opens the full hours/unplaced-lesson report; publication
stays separate, revision-checked and unavailable for partial, busy or stale reads.
Generation details, cancellation, retries, manual moves, pins and history remain
available. A finished generator run now says Generation finished rather than
claiming every lesson was placed; completeness comes from the timetable report.

- Frontend TypeScript, Vite build and all three Node suites passed: **24 tests**.
  New cases cover navigation/role guards, reachability of all resources, semester
  and availability scope, study-form eligibility, accurate review totals, safe
  generation retries and RU/HY/EN rendering. A lost generation response reuses
  the saved draft/revision/key. An uncertain or malformed draft-creation response
  blocks blind duplication and directs the user to existing drafts.
- Existing backend observability regressions passed: **13 tests** in isolated
  SQLite fixtures, with the existing Starlette/httpx warning. The only backend
  change is adding the new page/module names to safe client-error allowlists.
  No migration, scheduling/business-rule or permission change was made.
- Fresh headless Chrome checks run the actual React application against an
  in-memory API fixture: **17 assertions at 1280px and 17 at 360px**, including
  opening mobile navigation, table search, semester isolation, wizard steps,
  exact create/enqueue ordering, idempotency/revision fields, timetable-first
  order, explicit issue review, disabled publication for partial results and
  no automatic publish call. The flow switches from English to Armenian and
  checks horizontal document overflow. Desktop/mobile screenshots were inspected.
  Browser profiles, fixture data and screenshots remain ignored under
  `.runtime/admin-workspace-qa/`.
- These browser writes stay inside the API fixture; no new timetable or
  publication was created in the development database for acceptance. Live data
  generation, print and a full accessibility audit are not claimed. Armenian
  copy still benefits from native-speaker review.

## Timetable fit and lecturer default — 15 November 2026

Timetable headers no longer inherit the catalog tables' `nowrap` rule. The shared
grid defines its slot column explicitly and reserves space per weekday, wraps
long labels/names/badges inside their cells and keeps horizontal scrolling within
the grid region. Student, lecturer, dean and Planner views share this component.

Lecturers now land on their own timetable after login and session restoration,
without a lecturer picker. Their timetable explains its scope in RU/HY/EN and
uses the lecturer perspective so their own name is not repeated on every card.
The existing server predicate still enforces ownership independently of filters;
no schema, database data or backend runtime code changed.

- TypeScript and the Vite production build passed; the two frontend Node suites
  passed **15 tests**. Added checks cover lecturer default navigation, removal of
  the lecturer picker, scoped text in all three languages and long Armenian grid
  content. Timetable API regressions passed **29 tests**, including a second
  lecturer whose lessons remain inaccessible through page, legacy and facet
  reads. Ruff correctness checks and Git whitespace checks passed.
- Fresh headless Chrome layout checks used the real shared grid markup and app
  styles, with six fixtures combining RU/HY/EN and five/seven weekdays. Long
  Armenian subjects, lecturer names, rooms, subgroups and badges produced **zero
  text rectangles outside their cells** at CSS viewport widths **360, 800 and
  1264 px**, and no horizontal document overflow. A 360px iframe provided the
  mobile viewport because the installed Windows Chrome's top-level headless
  window has a 500px minimum. Inspected mobile/tablet screenshots; temporary
  fixture files, isolated profiles and screenshots remain ignored under
  `.runtime/grid-fit-qa/`. These are layout checks, not full signed-in browser,
  keyboard or print acceptance.
- Live API check with an existing demo lecturer's unchanged password passed:
  login 200, nine published lessons in the selected week all belonging to the
  signed-in lecturer, only that lecturer in facets, and zero results when a
  different lecturer ID was supplied. Logged out only the test session. The
  running Vite frontend serves the updated grid and default-page code, and
  proxied readiness remains 200.

## Database runtime repair — 15 November 2026

This supersedes the unverified/unapplied migration limitation in the dean
implementation record below. The reload-enabled development backend had loaded
the new account model while SQL Server remained at `0006_smtp_password_reset`.
Login queried the missing `User.faculty_id` column, and readiness returned 503.

- Used the local SQL Server administrator credential through an in-memory pipe
  for isolated migration checks and backup operations; it was not printed,
  persisted in scripts, or substituted for the application's runtime account.
- Full Alembic upgrade passed on an empty disposable SQL Server database.
  Created a native COPY_ONLY/CHECKSUM development backup, passed RESTORE VERIFYONLY,
  restored it into a second disposable database and successfully upgraded that
  copy from 0006 to 0007. Both disposable databases were removed. The verified
  pre-upgrade backup remains outside Git in the SQL Server data directory.
- With zero active jobs, stopped the API/coordinator/I/O containers, applied
  `alembic upgrade head` through a one-off Compose backend using the configured
  application database permissions, and restarted the original containers.
  No reset-token purge, seed, password reset or account recreation was performed.
- Restored-copy and live post-migration counts matched: User 20, Faculty 3,
  CourseGroup 6, ScheduleVersion 5, LessonAssignment 1038, LessonOccurrence 848,
  PublishedGroupSchedule 3, GenerationRun 16 and PersonalLessonNote 2.
- Live schema reports `0007_dean_suggestions`; API readiness and readiness through
  the frontend proxy return 200. Existing `admin.demo@example.invalid` login,
  catalog reads and version review reads return 200 using its unchanged locally
  stored password. Logged out only the verification session (204). No password
  or session secret was included in verification output.

These checks establish SQL Server schema compatibility and API login recovery;
fresh browser/mobile/keyboard/print acceptance remains unverified.

## Dean role and weekly timetable — 15 November 2026

Implemented the dean role, nullable faculty scope, safe published/draft version
reads and diff, non-binding suggestion lifecycle and admin dry runs, dean/admin
screens, server-derived weekly grids for all four roles, the local-date fix,
scoped overview counts, fictional dean seed accounts and additive migration
`0007_dean_suggestions`. P1/P2 roadmap items and optional design upgrades in the
implementation plan remain separate work.

- Full backend suite, executed with
  `docker exec chronocampus-backend-1 python -m pytest tests -q -rs` in the existing
  Linux/Python 3.11 container: **219 passed, 22 skipped**, 106.36 seconds. Tests
  isolate their SQLite state; the running development database was not migrated
  or seeded. The upstream Starlette/httpx deprecation warning remains.
- Skips: one Windows containment test, seven native Windows launcher tests,
  seven SQL Server queue cases (including Windows hard-death acceptance), six
  SQL Server password-recovery cases, and one concurrent-publication SQL Server
  case. Required isolated SQL databases were not configured. These are not passed
  SQL Server or Windows checks.
- New tests cover the administrator route matrix for dean/student/lecturer,
  mixed-faculty version privacy, revocation/scope revalidation, version/revision
  cursors, diffs, all proposal kinds, validation/quota/ownership, lifecycle and
  comments, expected-status races, audit privacy, shared dry-run/manual-move
  conflict codes, schedule/revision immutability, dean accounts/passwords,
  student-only registration, overview, bounded note authorization, probe and
  idempotent demo scopes. Route discovery uses the resolved OpenAPI paths to
  account for the installed FastAPI's deferred included routers.
- `npm --prefix frontend run typecheck` and `npm --prefix frontend run build`
  passed. `node frontend/tests/week-grid.test.mjs` passed five checks;
  `node frontend/tests/dean.test.mjs` passed seven. They cover local 01:00 UTC+4,
  semantic/server-timed grids, occupied extra/weekend slots, subgroup/parity and
  cancellation text, RU/HY/EN rendering, role navigation/guards, conditional dean
  scope, proposal bounds and the read-only review source boundary. No new runtime
  or development dependencies were added.
- Ruff correctness rules (`E4,E7,E9,F`) and `git diff --check` passed. Published
  page reads still use three SELECTs for both 7 and 517 lessons. Facets now use
  ten SELECTs, adding one constant-count calendar metadata query. Note saves use
  one bounded authorization/note SELECT plus the existing revision-lock SELECT.
- Migration frozen DDL passed a SQL Server-dialect compilation check, including
  the additive faculty FK/index, suggestion/comment tables and refused downgrade.
  **Live empty-database and restored-copy migration verification is unchecked**:
  the isolated-database attempt was denied with SQL Server error 262 (`CREATE
  DATABASE` permission denied in `master`). It failed before creating a database
  or backup. The live database remains at `0006_smtp_password_reset`; apply and
  verify 0007 with an authorized migration account before running this revision.
- No fresh browser, 360px layout, keyboard interaction, native-dialog focus or
  print acceptance was performed. Server rendering does not establish these.
  Armenian copy needs native-speaker review. See the new manual checking
  scenarios before demonstration or release. No push, PR or deployment was made.

## Earlier verification — 24 October 2026

Environment: native Windows, Python 3.11, Node 24, SQL Server with ODBC Driver 18. Development database restored from the original using a COPY_ONLY/CHECKSUM backup. The original database was not migrated or seeded.

## Navigation and long-page usability

The follow-up stays within the active UI. Desktop navigation can collapse to an icon rail, with named controls and a locally remembered preference; mobile keeps the full-label disclosure. A sticky desktop header, section links in the planner/diagnostics and a conditional back-to-top button keep navigation reachable. Section targets include a scroll offset and keyboard focus handling.

- Catalogs paginate 25 rows, with controls at both ends, page clamping after deletions and reset on search/resource changes. Editing opens in the existing native modal with errors and save/cancel controls inside it. Closing is disabled while a request is pending.
- Planner lessons use 25-row pages and preserve the current page across data refreshes when still valid. The published schedule requests 25 records per existing cursor page instead of 100; API endpoints, cursor semantics and backend code are unchanged. Both lists move to the start of results on an explicit page change.
- Large workload reports have bounded, keyboard-focusable scrolling and sticky column headings. Catalog navigation and support requests remain available while scrolling; support messages have a bounded conversation area that opens at the latest message.
- TypeScript and the production build passed. Existing checks rendered 36 UI states and 24 diagnostic states across RU/HY/EN. All 66 UI translation keys resolved. Another 36 focused checks covered page boundaries/callbacks, 25-row rendering, section-link targets/focus callbacks and modal close guards across the three languages. These are server-rendering and direct handler checks, not browser interaction tests.
- AST comparison found the same 29 API call expressions across seven screens; this does not obscure the intentional schedule page-size change above. No backend or dependency changes were made. Git whitespace checks passed.
- The connected browser inventory remains empty. Fresh visual inspection at desktop/mobile widths, persisted sidebar behavior in a browser and native focus restoration after closing a dialog remain unverified; no browser acceptance is claimed.
- Independent source review identified a focus problem in the compact catalog selector: changing an option moved focus away, interrupting arrow-key selection on some platforms. The selector now keeps focus; desktop catalog navigation buttons still transfer focus to the results. A focused handler check covers both paths. The reviewer could read current source but its environment blocked `git diff`, so its review does not establish diff provenance; parent checks supplied the comparison and build evidence.
- Following the reported disappearing password-eye control, catalog user editing now uses the same `PasswordInput` as sign-in/change/reset forms, retaining existing length limits and optional-password semantics. Focused rendering covers the catalog field in RU/HY/EN. The reported screenshot shows the older sign-in heading, so the teammate's checkout/runtime still needs to be identified before attributing that specific behavior to the current build.
- The user clarified that the eye disappears after switching browser tabs, and the screenshots show the former sign-in UI in Edge. [Microsoft documents](https://learn.microsoft.com/en-us/microsoft-edge/web-platform/password-reveal#visibility-of-the-control) that its native reveal button is removed when the password field loses focus. The current custom button renders independently of focus; the native Edge button is suppressed only inside `.password-field` to avoid duplicate/inconsistent controls. This diagnosis uses the supplied screenshots, source and official behavior documentation; the tab-switch scenario was not reproduced in a connected browser.

## UI polish

This update changes the active React interface and its design documentation only. [DESIGN.md](DESIGN.md) records the restrained visual direction and accessibility/responsive requirements. The backend, algorithms, migrations, dependencies and API contracts are unchanged.

- Navigation now has a labelled mobile disclosure, current-page semantics, keyboard Escape handling and a skip link. Forms, tables, badges, dialogs and spacing share the existing teal visual language with larger readable text and reduced-motion support.
- The planner explains the draft/generate/publish flow and has an explicit version-selection state. Catalogs group their sections, provide a mobile selector and search displayed reference labels. Schedule filters can be cleared; initial loading is distinct from an empty result. Password inputs have labelled visibility controls; support has explicit loading, empty, selected and closed states.
- TypeScript, production build and Git whitespace checks passed. An AST comparison verified that all **29 API calls in seven changed screens retain their request arguments**. No backend suite rerun was needed for these UI-only source changes.
- Render verification passed **36 UI states across RU/HY/EN**, including initial loading, password/reset fields, populated/cancelled lessons and dialog semantics; all **55 new translation keys** resolve in all three languages. Existing diagnostic render verification passed another **24 states**. CSS parsed successfully, and the eight checked text/action/semantic-color pairs exceeded 4.5:1 contrast; this is not a complete accessibility certification.
- The running local frontend, updated stylesheet and proxied API readiness endpoint returned HTTP 200. The connected browser surface was unavailable, so **fresh browser screenshots, responsive visual inspection, keyboard interactions and password-toggle interactions were not executed**. Server rendering and source review do not replace those checks. Earlier screenshots were used only as baseline context.
- Independent source review found one low-severity issue: the password visibility target was smaller than the design contract. It was enlarged to 40px on desktop and 44px on mobile; table action targets were aligned as well. No critical/high/medium issue was confirmed. The reviewer ran the build, while its command policy blocked some other checks; the parent session supplied the TypeScript and AST verification above. This is source-review evidence, not browser acceptance.

## Hosted CI, repository migration and delivery

The active repository is [nemsime/ChronoCampus](https://github.com/nemsime/ChronoCampus). Its initial `main` was copied from the previous repository's remote `main`; the accumulated runtime and CI work is proposed in [PR #1](https://github.com/nemsime/ChronoCampus/pull/1). Git history and all existing remote branches were preserved. Earlier PRs and discussions remain in the previous repository.

- [Hosted run 40091309001](https://github.com/nemsime/ChronoCampus/actions/runs/40091309001), for feature head `9a7a9aa`, passed all required jobs against GitHub's proposed merge result: Windows **144 passed, 8 skipped**, Ubuntu **136 passed, 16 skipped**, frontend typecheck/build passed, aggregate **CI passed**. Both backend jobs reported one upstream deprecation warning. SQL Server tests require opt-in local fixtures; Windows-only cases skip on Ubuntu. The full local SQL Server results below remain the evidence for database behavior.
- Branch protection was configured and read back before merging: pull requests, current base, resolved conversations and the `CI` check from the GitHub Actions app are required; administrators are included; force push and deletion are disabled. No minimum teammate approval count is configured. The PR changed from `BLOCKED` with pending CI to `CLEAN` after successful checks.
- Actionlint 1.7.12 and Git whitespace checks passed. Independent CI code/architecture review found no concrete blocking defect; hosted execution was its outstanding verification condition, now satisfied for the PR checks. The delivery job is correctly skipped on pull requests and must still be verified on the first successful `main` run.
- The workflow publishes a commit-identified source/frontend archive only after successful `main` validation. It performs no server deployment, database migration or automatic local installation. See [delivery instructions](../../delivery.md) and [CI scope](ci.md).
- The old repository's [run 40082491033](https://github.com/qaneee/ChronoCampus/actions/runs/40082491033) explicitly reports a billing restriction. This supersedes the earlier record that its cause was unknown. Migration enables CI under the new owner; it does not repair the old owner's billing. Invitations restoring write access were issued to `qaneee` and `manemnatsakanyan0`; acceptance is recipient-controlled.

This section supersedes earlier statements about unavailable hosted CI, unverified Linux process tests and pending branch protection. Browser, external SMTP and monitoring-container acceptance remain outside the hosted checks. The local application remained ready during repository migration.

## Local durable runtime

This section supersedes the earlier single-process limitations and schema/test counts. The originally verified launch was native Windows through `scripts/local.ps1`: one API, one generation coordinator, one mail/maintenance worker, Vite, and at most one temporary solver process. Linux launcher support was added afterward; its process-group, stop, parent-death, and partial-start behavior is covered by the Linux launcher tests. SQL Server stores the queue; Redis, containers and public hosting are not required. Operational instructions are in [local-runtime.md](../../local-runtime.md).

- Full backend suite with the publication fixture and both isolated queue databases enabled: **159 passed**, one upstream Starlette/httpx deprecation warning, 86.68 seconds. This includes 14 real SQL queue cases across RCSI OFF and ON. Concurrent coordinators cannot claim two generation jobs; owners blocked beyond lease/deadline expiry cannot renew or apply results. Snapshot preparation exceeding a lease stays on its first attempt with independent heartbeats. Hard-killing a coordinator terminates its solver; recovery completes attempt two using the same snapshot hash.
- Linux launcher acceptance covers **7 tests**, including partial readiness-file writes, an exited group leader, and descendants that ignore SIGTERM. The available local backend suite passed **143 tests, 16 skipped** in 44.24 seconds on 24 October 2026. Ruff correctness checks and Git whitespace checks passed. Windows-only and opt-in SQL Server cases were skipped locally; the Windows CI job remains required. These Linux checks validate launcher process ownership and cleanup, not connectivity to a separately configured SQL Server.
- Process tests exercised malformed/oversized IPC, output backpressure, timeouts, cancellation, memory limits, lease loss and parent death on Windows. Launcher tests cover occupied ports, stale PID identity, partial starts, repeated stop, child/grandchild containment, and supervisor death during native process creation. The latter uses creation-time Windows Job Object membership rather than a later assignment.
- Mail tests cover atomic encrypted enqueue, key errors/rotation, bounded retries, stable message identity, expiry and single-use reset behavior. Expiry during SMTP TLS setup or local file synchronization prevents submission/publication. Maintenance removes bounded expired data while retaining active references. Actual university SMTP delivery was not tested.
- Read-path tests cover bounded SQL queries, pagination, scope-bound cursors, and session/membership changes during reads. Recorded page SELECT count stayed at three for both 7-row and 517-row fixtures; facets used nine. This justified retaining uncached, private reads rather than adding Redis or another cache. It is a query-count check, not a load benchmark.
- Ruff 0.17.2 correctness rules (`E4,E7,E9,F`), frontend TypeScript, production build and whitespace checks passed. Focused frontend logic/render checks cover idempotent launch retries, cancellation, attempt history and safe diagnostics. A final server-rendered check passed 24 component/language states across RU/HY/EN, including retry and cancellation. Server rendering does not verify browser interactions or responsive layout.
- Migration `0004_jobs` passed on empty SQL Server databases and restored legacy/development copies after native COPY_ONLY/CHECKSUM backups and `RESTORE VERIFYONLY`. The development cutover then stopped the old application, verified zero active legacy runs, took and verified a fresh backup, and applied the migration. Counts remained User 22, ScheduleVersion 6, LessonAssignment 3120, GenerationRun 5 and PersonalLessonNote 0. Original database `ChronoCampus` remains unchanged. Backup paths and disposable database identifiers are retained locally outside Git.
- Actual local launcher acceptance passed start/status, repeated start with the same instance, stop, repeated stop, process ownership checks, port release and restart. The restarted group remained ready. Direct API health/readiness, frontend and readiness through the Vite proxy returned HTTP 200. Both workers reported fresh SQL heartbeats. Administrator diagnostics/metrics/history returned 200, student diagnostics returned 403, and anonymous diagnostics returned 401. Bounded reads returned 333 distinct administrator lessons over four pages and 43 student lessons over one page for the tested 31-day interval; filtered and cleared-filter requests returned 200. Existing published data was not edited for these checks.
- Independent code and architecture reviews found lease-lock timing, preparation heartbeat, mail-expiry, empty-filter and launcher-creation issues; repairs and regression checks were completed. Final code recommendation: **APPROVE**; architecture status: **CLEAR**. Native role models were unavailable, so separate local Codex CLI sessions loaded the installed role instructions; the failed native launches are not counted as review evidence. Reviewers inspected source and independently ran static diagnostics; the full SQL/test results above were run by the parent session.
- Fetched `origin/main`, preserved the existing local commits, and integrated feature commit `7ad21e9` into local `main` by fast-forward in a separate worktree. Its tree exactly matched the tested feature tree; there were no conflict resolutions or code differences requiring another test run. The active checkout stayed on `codex/local-runtime`, and the running group stayed ready. No remote branch was pushed.

Verification boundaries at that stage: the automatic approval review blocked a standalone Chrome launch without a detailed reason, and the supported in-app browser was unavailable. There was therefore **no fresh browser/visual acceptance** for this update; earlier screenshots do not establish it. Linux process containment, Docker/Prometheus/Grafana rendering, university SMTP and public hosting had not been executed. Hosted CI was still blocked in the previous repository; the newer hosted verification is recorded above. Per-instance logs rotate, but old instance files and durable job/audit history have no global retention policy.

## Draft revision isolation

Draft-only writes previously advanced the shared data revision: completing one queued generation, creating another draft, pinning its lesson, or cancelling its lesson made unrelated queued results stale. These writes now keep the database revision lock without changing shared inputs. The edited draft still advances its own revision; catalog changes and publication still invalidate older snapshots.

- Four regression scenarios failed on the original implementation and passed after the fix. Seven new cases cover independent queued generations, other-draft edits, protection of edits in the same draft, and publication invalidation. All **15 workflow tests passed**.
- Full backend suite with `CHRONOCAMPUS_TEST_DATABASE=ChronoCampus_MigrationTest_20261024`: **54 passed**, including concurrent conflicting publications on SQL Server. One upstream Starlette/httpx deprecation warning remains.
- The seven new scenarios and the existing catalog-staleness scenario also passed through the API using a newly created, Alembic-migrated SQL Server database, `ChronoCampus_RevisionTest_20261024_145812_032cc5`. All eight assertions/report entries passed; these small fixtures do not constitute a performance benchmark.
- Ruff 0.17.2 correctness checks (`E4,E7,E9,F`), Python compilation, frontend TypeScript, production build, and Git whitespace checks passed.
- The local development API was restarted after confirming zero queued/running jobs. API liveness/readiness, the frontend, and readiness through the Vite proxy returned HTTP 200.

No schema migration or dependency was added. This fix retains the single API process and in-process executor; durable jobs, a separate generator process, and multi-process recovery remain future work.

## CI and main integration

The current integration adds CI after PR #16 (manual-correction/room-deletion fixes) and PR #15 (observability) were merged into remote `main`. PR #15's conflict resolution dropped the room-equipment cleanup. This integration restores it after recording the room's audit snapshot; both remain in the same transaction.

- Full local backend suite, including the opt-in SQL Server concurrency test: **47 passed**, one upstream Starlette/httpx deprecation warning.
- Both new repair/deletion regression scenarios also passed through the API against two separately created and migrated SQL Server databases. Invalid manual moves and incomplete publication were rejected; valid individual repairs succeeded. A failed room deletion retained its equipment and wrote no false success audit. A successful deletion removed links, retained the equipment catalog, and audited the original equipment IDs.
- Ruff 0.17.2 correctness rules (`E4,E7,E9,F`), frontend TypeScript, production build, and Git whitespace checks passed.
- [CI](ci.md) now defines hosted backend/frontend checks and the aggregate `CI` result. The hosted SQL Server test is deliberately skipped; its local run above supplies the SQL Server evidence. Branch protection remains an administrator configuration step, separate from installing this workflow.
- Workflow syntax and expressions passed actionlint 1.7.12. Local `main` integration matched the tested feature tree; both repair/deletion tests passed again from that checkout.
- Hosted validation is **blocked**, not passed: [PR #17's first Actions run](https://github.com/qaneee/ChronoCampus/actions/runs/40082282465) ended with `startup_failure` before any jobs or check runs were created. GitHub registered the run under an empty-name `BuildFailed` workflow, exposed no logs, and refused a rerun. The available account cannot read Actions administration settings. The underlying account/service restriction has not been established; billing is not asserted as the cause. PR #17 remains open pending a real successful hosted run.

## Observability update

Implementation and operator instructions: [Диагностика](../../observability.md). The current schema is **0003_observability**. This section supersedes the earlier schema/test counts below; it does not extend the earlier browser acceptance to the new diagnostics page.

- Backend suite with the isolated SQL Server concurrency test enabled: **45 passed**, one upstream Starlette/httpx deprecation warning. Coverage includes correlated safe errors, administrator-only diagnostics, rollback-consistent audit, persisted progress/history, failed/interrupted runs, rotation, scoped scraper credentials, bounded browser reports, schema readiness, comparison hashes, SQL counters, and failure of the progress/log sinks.
- `uvx ruff check --isolated --select E4,E7,E9,F backend/app backend/tests backend/alembic`: passed. These are the explicitly selected correctness rules; no claim is made that all optional Ruff style/refactoring rules pass. Python compileall passed.
- Frontend typecheck and production build passed. Literal translation-key checks passed. Eighteen server-rendered component/language states passed, covering queued/running/complete/failed/interrupted runs and the diagnostics shell across RU/HY/EN. This is not a visual or browser interaction test.
- Native SQL Server migration: verified COPY_ONLY/CHECKSUM backups, empty database upgrade, restored legacy-copy upgrade, and development upgrade. Legacy counts remained Faculty 2, Major 5, CourseGroup 3, User 4, ScheduleEntry 8. Development counts remained User 22, ScheduleVersion 6, LessonAssignment 3120, GenerationRun 5, PersonalLessonNote 0. New tests ran in separately named isolated databases.
- SQL Server generation acceptance in the isolated empty/migrated database: CP-SAT and greedy/local each produced a complete four-lesson result. Ten and six progress transitions respectively persisted; request IDs matched the initiating requests, comparison hashes matched identical inputs, and five audit events persisted. Both algorithms used seed 7. This small diagnostic check is not a new university-scale performance benchmark.
- Running development API after restart: liveness/readiness 200, schema 0003 available, administrator diagnostics 200, student 403, anonymous 401, five pre-existing runs retained. Windows process-memory readings were available; log-write failures were zero. API login events correlated with transactional audit. Demo passwords were absent from the JSON log. The frontend and its diagnostics module were served successfully on port 3000.
- Official **promtool 3.13.5** validated the scrape configuration and all seven alert rules. The configuration check substituted local paths for Docker mount paths and used a dummy credential file; the scrape target and rule expressions were preserved. Metrics fetched from the running API passed `promtool check metrics`. Grafana dashboard JSON, monitoring YAML and PowerShell setup syntax parsed successfully.

Limits for this update: Docker is not installed, so the Prometheus/Grafana containers, container-to-host connectivity and Grafana rendering were not executed. No browser was connected to the supported UI automation surface, so new diagnostics interactions and responsive layout have no fresh visual acceptance. Native specialist agents were unavailable; implementation/review was performed in the primary session. External alert delivery, Loki and distributed tracing are not configured. Runtime logs, credentials, verified backups and local test artifacts remain outside Git.

## Earlier delivery record — before observability

### Automated checks

- `pytest tests -q` with `CHRONOCAMPUS_TEST_DATABASE=ChronoCampus_MigrationTest_20261024`: **32 passed**. One upstream Starlette/httpx deprecation warning; no failed tests.
- Ruff static checks on backend application, tests, and migrations: passed.
- Frontend `npm run typecheck` and `npm run build`: passed. Active application compiles with strict TypeScript; archived prototype components are outside its import graph.
- Skill validator: `skills/repo-workflow/SKILL.md` valid.
- Migrations 0001/0002 applied successfully to a restored legacy development database and an empty isolated SQL Server test database (33 tables). Legacy catalogs remained intact.

The closing readiness review repeated all 32 tests, Ruff, typecheck, and the production build successfully. Alembic reports `0002_exceptions (head)`. Ordinary tests now explicitly isolate startup database recovery, so running legacy health/API tests cannot interrupt generation jobs in the developer's configured database. A rendered-component check confirms that an empty issue list produces no error banner while a real room-capacity error remains visible and translated. Both local HTTP endpoints returned 200 after the final changes.

The delivered entry point uses the modular API and SQL Server data throughout. It builds on the existing repository and preserved catalogs; the old frontend prototype remains reference code outside the active application. Local diploma functionality is implemented across all three layers. University mail delivery and unconfirmed real-world calendar/workload parameters remain configuration/acceptance items listed below, not claimed as verified production operation.

Coverage includes dynamic fifth/sixth slots, partial first-week parity, forbidden extra slots, closure enforcement, nested student conflicts, capacity/type/equipment, external published occupancy, pins, exact hours, holiday exemptions, emergency makeup, missing teaching periods, partial publication rejection, stale generation results, stable note identity after a move, role/privacy enforcement, temporary passwords, CSRF, one-use reset tokens, and private feedback statuses. A real SQL Server concurrency test sends two conflicting publish requests: one succeeds and the other is rejected with teacher/room conflicts.

### Live API and browser

The final generation pass used the running API and development SQL Server, seed 7, CP-SAT with a 60-second search budget. Previously published occupancy outside the selected cohorts remained active.

| Dataset | Dated occurrences | Result | Total generation time |
| --- | ---: | --- | ---: |
| Four full-time cohorts | 960 | Complete, independently validated, published; FEASIBLE | 64.20 s |
| One part-time cohort | 120 | Complete, independently validated, published; FEASIBLE | 62.31 s |

These totals include preparation. Optimality was not proved; student/teacher windows and other soft costs remain in the reports. This demonstrates feasibility on synthetic diploma-scale data, not a performance guarantee for every university dataset. Re-running a subset considers published schedules outside that subset, so changing external occupancy changes the input problem.

Student login returned 144 relevant lessons, note save/read/delete succeeded, and administrator APIs returned 403 for the student. Browser checks with headless Chrome exercised real administrator/student login, RU/HY/EN switching, saved and reopened a note, created a student request, replied and closed it as administrator. A separate browser pass created, edited, and deleted a temporary subject through the catalog form. No JavaScript runtime exceptions were observed in these passing checks. At a 390-pixel viewport the schedule had no horizontal overflow. Desktop and mobile screenshots were visually inspected. Native dialogs were used for notes and feedback.

Repeated seeding preserved record counts and the password-file hash. Original database counts remained Faculty 2, Major 5, CourseGroup 3, User 4, ScheduleEntry 8. All development writes stayed in the copied database; SQL concurrency fixtures used the separately named test database.

### Explicit limits

- University SMTP delivery, Docker execution, and public HTTPS hosting were not tested. Password recovery was verified with locally captured email files.
- Exact university teaching dates, part-time sessions, academic-hour settings, and English workload details still require confirmation. Demo defaults are labeled separately.
- Automatic exam scheduling, Word import, Microsoft SSO, and general notifications are outside this version.
- This deployment supports one API process. Multi-process jobs and durable SMTP retries require additional infrastructure.
- The planner uses current rules to report conflicts after catalog changes; previously published schedules remain visible until an administrator publishes a replacement.
- Materialized workloads are protected against identity-changing edits; an in-place curriculum revision workflow is not implemented.
- Native specialist review could not run because the installed role models were unavailable. The implementation was reviewed and tested in the primary session; no independent agent approval is claimed.

Run the README acceptance steps after changing domain rules. Credentials, email captures, local execution scripts, and screenshots remain in ignored local files rather than Git.
