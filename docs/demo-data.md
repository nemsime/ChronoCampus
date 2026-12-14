# Demonstration data provenance

Nine legacy Word documents were read through Microsoft Word, read-only with macros disabled. No academic-year range establishing current validity was found. They inform structure, not a confirmed current timetable or authoritative curriculum. The original documents are not kept in this repository.

| Source | Tables read | Use |
| --- | ---: | --- |
| `B1kurs1-1.doc` | 29 | Full-time lesson/subgroup layout |
| `B2kurs1-1.doc` | 29 | Full-time lesson/subgroup layout |
| `B3kurs1-1.doc` | 32 | Full-time lesson/subgroup layout |
| `B3kurs1.doc` | 30 | Full-time lesson/subgroup layout |
| `B4kurs1.doc` | 30 | Full-time lesson/subgroup layout |
| `heraka-1-kurs.doc` | 8 | Part-time session layout |
| `heraka-2-kurs.doc` | 11 | Part-time session layout |
| `heraka-3kurs.doc` | 9 | Part-time session layout |
| `heraka-4-kurs.doc` | 16 | Part-time session layout |

Observed: weekday columns, blocks 1–2 / 3–4 / 5–6 / 7–8 and additional 9–10 for part-time; lecture/laboratory/practical markers (`Դաս`, `Լաբ`, `Գործ`); nested subgroup splits. Mapping `Գործ` to practical is a demo assumption pending confirmation. Documents were inspected for data, not visually certified or automatically imported.

The seed reuses FIA/FCS faculties and adds DEMO majors/cohorts: four full-time and one five-year part-time cohort, nominal capacity 40 each, two subgroups of 20, four lab groups of 10. Twelve fictional lecturers, twelve rooms, and five student accounts form a working example. No Word-listed individual was imported as a demo user.

Subjects include mathematical analysis, OOP, physics, computer architecture, QA, and business. Hours and room allocations are illustrative, informed by the document structure and user examples rather than official curriculum totals. Lighter part-time load is a demonstration; actual session dates remain unconfirmed.

Demo autumn terms: 1 September 2026–29 January 2027; teaching: 1 September–18 December (16 calendar weeks). This does not assert that the university always ends classes on 18 December. Exact dates are administrator settings. A 21 September holiday demonstrates separate cancelled-hour accounting.

The idempotent seed is restricted to `ChronoCampus_Development`. It reuses existing records, but regenerates passwords for every seeded demo account on each run and revokes their active sessions. The current random passwords are stored only in ignored `backend/.demo-credentials.json`; previous passwords cannot be recovered. The original database and non-demo records are preserved.

After migration 0007, the seed also provisions two fictional dean accounts: `dean.demo@example.invalid` has university-wide scope, and `dean.faculty1.demo@example.invalid` is scoped to the first seeded faculty (FIA). Their random passwords join the same ignored credentials file and rotate on each seed run. Seed idempotency and both faculty scopes are covered by isolated tests. No real university dean or identity is implied. Create a draft and submit suggestions through these accounts for the review scenarios; the seed does not manufacture review decisions.

For an existing demo database, `python -m app.manage seed-demo-deans` adds only
missing dean accounts. It requires the demo FIA faculty and groups and accepts
only `ChronoCampus_Development`. It merges new random credentials into the
ignored credentials file, leaves existing accounts and their passwords/sessions
alone, and preserves every schedule version and assignment. Running it again
keeps both dean passwords and the shared data revision unchanged. It rejects an
existing account with either demo email if that account has a different role.

The faculty dean's demo groups are `DEMO-1-26`, `DEMO-2-26` and `DEMO-5-26`;
university-wide access includes other faculties. The current development DB has
saved draft and published versions ready for review; no new timetable, publication
or suggestion decision was manufactured for this setup. Credentials stay in
`backend/.demo-credentials.json` and are never printed in command output.

## Official ITTE groups

`backend/app/fixtures/itte-groups-2026-11.json` lists the ՏՀՏԷ institute's 130
groups and their students as of 1 November 2026, taken from the institute's roster
by group (`THTE_hamakazm_10_2026.xlsx`). It keeps only group codes, program, study
form, year of study and the student totals; no names. Its per-year totals match the
roster's own total rows (2,592 students). The part-time sheet lists a second
`ՏՏ418`; every other part-time code starts with `Հ`, so the fixture stores it as
`ՀՏՏ418` and records the original code.

`python -m app.manage replace-demo-with-itte` replaces the demo data in
`ChronoCampus_Development` only:

- It deletes the demo (`FIA`, `FCS`) and synthetic (`SYN-*`) faculties with their
  groups, subgroups, workloads and every timetable that covers them, the seeded
  `@example.invalid` students of those groups, and the demo seed's teaching centre
  (building 90, rooms `D001`-`D012` and its "Demo" equipment: with those rooms in the
  catalog, generation fails even for the synthetic groups). Any other student of a
  deleted group stays, without a group; deans of the deleted faculties move to
  `ՏՀՏԷ`. Lecturers, subjects, terms and the synthetic campus stay.
- It adds the `ՏՀՏԷ` faculty, one major per program, study form and specialty (a
  bachelor major's code is the specialty number, a master's adds 100) and a course
  group per roster group with its student count as capacity. Durations: bachelor 4
  years full-time and 5 part-time, master 2 full-time and 3 part-time. The 16 groups
  with no students are skipped, since a course group needs a positive capacity.
  Major names are placeholders such as `ՏՀՏԷ 19 (bachelor, full-time)`.
- It creates each group's students (2,592), with synthetic names and emails such as
  `itte.tt619.07@example.invalid` (`Հ` h, `Մ` m, `ՏՏ` tt, `Ս` s), and confirms their
  enrollment so they see their timetable with student rosters on or off. Their
  passwords are written to the ignored `backend/.itte-credentials.json`; the deleted
  students are dropped from the other two credential files.
- It moves the synthetic curriculum onto twelve groups: software engineering onto
  `ՏՏ619`-`ՏՏ319`, systems engineering onto computer engineering `ՏՏ621`-`ՏՏ321`, and
  the part-time years II-V onto `ՀՏՏ520`-`ՀՏՏ220`. A full-time group keeps only as
  many practical and lab subgroups as it needs for them to stay no larger than the
  synthetic ones (38 and 27 students), and the other subgroups' lessons are dropped;
  a part-time group keeps all of its subgroups. Subgroups are split evenly, and
  students fill them in order. Both timetables then generate completely with the
  default 60-second search.

Running it again changes nothing; an existing group whose size differs from the
fixture is reported, not changed.
