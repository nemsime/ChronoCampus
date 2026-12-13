import { useEffect, useState } from "react";
import { CalendarCheck, Plus, Trash2 } from "lucide-react";
import { api } from "./api";
import { EmptyState, ErrorBox, LoadingState, localDay, useAction } from "./common";
import { useLanguage } from "./i18n";

type Dates = { starts_on: string; ends_on: string };
type Term = Dates & { id: number; name: string; academic_year: string };
type Calendar = Dates & {
  holidays: { day: string; name: string }[];
  exam_weeks: Dates[];
  week_pattern: "every" | "every_other" | "alternating";
  first_week: "odd" | "even";
};

export function calendarPayload(value: Calendar): Calendar {
  return {
    ...value,
    first_week: value.week_pattern === "every_other" ? value.first_week : "odd",
    holidays: value.holidays.map(({ day, name }) => ({ day, name: name.trim() })),
  };
}

export function calendarProblem({ starts_on, ends_on, holidays, exam_weeks }: Calendar) {
  if (ends_on < starts_on || Date.parse(ends_on) - Date.parse(starts_on) > 370 * 86400000) return "invalid_dates";
  const outside = (day: string) => day < starts_on || day > ends_on;
  if (holidays.some(h => outside(h.day))) return "outside_term";
  if (new Set(holidays.map(h => h.day)).size !== holidays.length) return "duplicate_holiday";
  let previousEnd = "";
  for (const range of [...exam_weeks].sort((a, b) => a.starts_on.localeCompare(b.starts_on))) {
    if (range.starts_on > range.ends_on) return "invalid_dates";
    if (outside(range.starts_on) || outside(range.ends_on)) return "outside_term";
    if (range.starts_on <= previousEnd) return "overlapping_exam_weeks";
    previousEnd = range.ends_on;
  }
  return null;
}

export function CalendarFields({ value, update }: { value: Calendar; update: (fields: Partial<Calendar>) => void }) {
  const { t } = useLanguage();
  const { starts_on, ends_on, week_pattern, first_week, holidays, exam_weeks } = value;
  const dateBounds = { type: "date", required: true, min: starts_on, max: ends_on };
  return <>
    <section className="panel form-stack">
      <h2>{t("calendarDates")}</h2>
      <div className="form-grid">
        <label>{t("starts_on")}<input type="date" required value={starts_on}
          onChange={e => update({ starts_on: e.target.value })} /></label>
        <label>{t("ends_on")}<input type="date" required min={starts_on} value={ends_on}
          onChange={e => update({ ends_on: e.target.value })} /></label>
        <label>{t("calendarPattern")}
          <select value={week_pattern} onChange={e => update({ week_pattern: e.target.value as Calendar["week_pattern"] })}>
            <option value="every">{t("every")}</option>
            <option value="every_other">{t("calendarEveryOther")}</option>
            <option value="alternating">{t("calendarAlternating")}</option>
          </select>
        </label>
        {week_pattern === "every_other" && <label>{t("calendarTeachingWeeks")}
          <select value={first_week} onChange={e => update({ first_week: e.target.value as Calendar["first_week"] })}>
            <option value="odd">{t("calendarOdd")}</option>
            <option value="even">{t("calendarEven")}</option>
          </select>
        </label>}
      </div>
      {week_pattern !== "every" && <p>{t(week_pattern === "alternating" ? "calendarAlternatingHelp" : "calendarParityHelp")}</p>}
    </section>
    <section className="panel form-stack">
      <div className="inline">
        <h2>{t("holidays")}</h2>
        <button className="secondary" type="button" onClick={() => update({ holidays: [...holidays, { day: "", name: "" }] })}>
          <Plus size={16} aria-hidden="true" />{t("calendarAddHoliday")}
        </button>
      </div>
      <p>{t("calendarHolidaysHelp")}</p>
      {holidays.map((holiday, index) => <div className="calendar-row" key={index}
        role="group" aria-label={`${t("holidays")} ${index + 1}`}>
        <label>{t("day")}<input {...dateBounds} value={holiday.day} autoFocus={!holiday.day}
          onChange={e => update({ holidays: holidays.map((row, i) => i === index ? { ...row, day: e.target.value } : row) })} /></label>
        <label>{t("name")}<input required maxLength={150} pattern=".*\S.*" value={holiday.name}
          onChange={e => update({ holidays: holidays.map((row, i) => i === index ? { ...row, name: e.target.value } : row) })} /></label>
        <button type="button" className="danger-text" aria-label={`${t("delete")} · ${t("holidays")} ${index + 1}`}
          onClick={() => update({ holidays: holidays.filter((_, i) => i !== index) })}>
          <Trash2 size={18} aria-hidden="true" />
        </button>
      </div>)}
    </section>
    <section className="panel form-stack">
      <div className="inline">
        <h2>{t("calendarExamWeeks")}</h2>
        <button className="secondary" type="button" onClick={() => update({ exam_weeks: [...exam_weeks, { starts_on: "", ends_on: "" }] })}>
          <Plus size={16} aria-hidden="true" />{t("calendarAddExam")}
        </button>
      </div>
      <p>{t("calendarExamsHelp")}</p>
      {exam_weeks.map((range, index) => <div className="calendar-row" key={index}
        role="group" aria-label={`${t("calendarExamWeeks")} ${index + 1}`}>
        <label>{t("starts_on")}<input {...dateBounds} value={range.starts_on} autoFocus={!range.starts_on}
          onChange={e => update({ exam_weeks: exam_weeks.map((row, i) => i === index ? { ...row, starts_on: e.target.value } : row) })} /></label>
        <label>{t("ends_on")}<input {...dateBounds} min={range.starts_on || starts_on} value={range.ends_on}
          onChange={e => update({ exam_weeks: exam_weeks.map((row, i) => i === index ? { ...row, ends_on: e.target.value } : row) })} /></label>
        <button type="button" className="danger-text" aria-label={`${t("delete")} · ${t("calendarExamWeeks")} ${index + 1}`}
          onClick={() => update({ exam_weeks: exam_weeks.filter((_, i) => i !== index) })}>
          <Trash2 size={18} aria-hidden="true" />
        </button>
      </div>)}
    </section>
  </>;
}

export function AcademicCalendar({ onOpenSetup }: { onOpenSetup: () => void }) {
  const { t } = useLanguage();
  const [terms, setTerms] = useState<Term[]>();
  const [termId, setTermId] = useState<number>();
  const [calendar, setCalendar] = useState<Calendar>();
  const [dirty, setDirty] = useState(false);
  const [saved, setSaved] = useState(false);
  const { busy, error, setError, run } = useAction();
  const canLeave = () => !dirty || window.confirm(t("calendarDiscard"));

  useEffect(() => {
    let active = true;
    void api<Term[]>("/admin/catalog/terms").then(rows => {
      if (!active) return;
      const sorted = rows.sort((a, b) => b.starts_on.localeCompare(a.starts_on));
      const today = localDay();
      setTerms(sorted);
      setTermId((sorted.find(row => row.starts_on <= today && today <= row.ends_on) || sorted[0])?.id);
    }).catch(failure => { if (active) setError(failure); });
    return () => { active = false; };
  }, [setError]);

  useEffect(() => {
    if (!termId) return;
    let active = true;
    void api<Calendar>(`/admin/academic-calendar/${termId}`)
      .then(data => { if (active) setCalendar(data); })
      .catch(failure => { if (active) setError(failure); });
    return () => { active = false; };
  }, [termId, setError]);

  return <>
    <header className="page-heading page-hero">
      <div className="page-hero-copy">
        <h1 className="inline"><CalendarCheck size={26} aria-hidden="true" />{t("academicCalendar")}</h1>
        <p>{t("calendarHelp")}</p>
      </div>
      <button type="button" className="secondary" disabled={busy} onClick={() => { if (canLeave()) onOpenSetup(); }}>{t("semester")}</button>
    </header>
    {terms?.length === 0 ? <EmptyState title={t("semesterFirst")} /> : <>
      {terms && <div className="toolbar">
        <label className="toolbar-field">{t("term_id")}
          <select value={termId} disabled={busy} onChange={event => {
            if (!canLeave()) return;
            setCalendar(undefined);
            setDirty(false);
            setSaved(false);
            setError(null);
            setTermId(Number(event.target.value));
          }}>
            {terms.map(term => <option value={term.id} key={term.id}>{term.name} · {term.academic_year}</option>)}
          </select>
        </label>
      </div>}
      {!calendar && !error && <LoadingState />}
      {!calendar && <ErrorBox error={error} />}
      {calendar && <form aria-busy={busy} onSubmit={event => {
        event.preventDefault();
        const problem = calendarProblem(calendar);
        if (problem) { setError(problem); return; }
        void run(async () => {
          setCalendar(await api<Calendar>(`/admin/academic-calendar/${termId}`, "PUT", calendarPayload(calendar)));
          setDirty(false);
          setSaved(true);
        });
      }}>
        <fieldset className="calendar-fields form-stack" disabled={busy}>
          <CalendarFields value={calendar} update={fields => {
            setCalendar({ ...calendar, ...fields });
            setDirty(true);
            setSaved(false);
            setError(null);
          }} />
        </fieldset>
        <ErrorBox error={error} />
        <div className="actions">
          <button type="submit" disabled={busy || !dirty}>{t("calendarSave")}</button>
          {saved && <span role="status" className="badge success">{t("saved")}</span>}
        </div>
      </form>}
    </>}
  </>;
}
