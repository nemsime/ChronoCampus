import { type FormEvent, useEffect, useState } from "react";
import { RefreshCw, UsersRound } from "lucide-react";
import { api } from "./api";
import { ErrorBox, LoadingState, useAction } from "./common";
import { useLanguage } from "./i18n";

type Subgroup = { id: number; label: string; capacity: number };
type Transfer = { id: number; status: "pending" | "approved" | "rejected"; reason: string; target_label: string };
type Grouping = {
  enabled: boolean;
  confirmed: boolean;
  needs_subgroup: boolean;
  pending: boolean;
  current_group_id: number | null;
  current_group_label: string | null;
  groups: Subgroup[];
  requests: Transfer[];
  transfers_enabled: boolean;
};
type GroupingSettings = {
  grouping_mode: "auto" | "manual";
  subgroup_max_size: number;
  course_sizes: Record<string, number>;
  transfers_enabled: boolean;
  transfers_need_approval: boolean;
  customized: boolean;
};
type GroupingValues = Omit<GroupingSettings, "customized">;
type BoardStudent = { id: number; display_name: string | null; email: string; small_group_id: number | null };
type Board = { students: BoardStudent[]; subgroups: (Subgroup & { occupied: number; limit: number })[] };
type RosterOptions = {
  enabled: boolean;
  grouping: GroupingSettings;
  terms: { id: number; name: string }[];
  groups: { id: number; group_code: string }[];
  subgroups: (Subgroup & { course_group_id: number })[];
};
type RosterRequests = {
  enrollments: { id: number; display_name: string; email: string; course_group_id: number }[];
  transfers: { id: number; display_name: string; course_group_id: number; target_label: string; reason: string }[];
};
type ImportIssue = { line: number; code: string };
type ImportReport = { imported: number; errors: ImportIssue[]; warnings: ImportIssue[] };

function useStudentGrouping(refreshSignal = 0) {
  const [state, setState] = useState<Grouping>();
  const [failure, setFailure] = useState<unknown>(null);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let active = true;
    setFailure(null);
    void api<Grouping>("/student-groups/me")
      .then(data => { if (active) setState(data); })
      .catch(error => { if (active) setFailure(error); });
    return () => { active = false; };
  }, [revision, refreshSignal]);
  return { state, failure, refresh: () => setRevision(value => value + 1) };
}

export function StudentGroupingNotice({ state }: { state?: Grouping }) {
  const { t } = useLanguage();
  if (!state?.enabled) return null;
  if (!state.confirmed) return <p className="notice warning" role="status">{t("rosterEnrollmentPending")}</p>;
  if (state.needs_subgroup) return <p className="notice warning" role="status">{t("rosterSubgroupUnassigned")}</p>;
  return null;
}

export function StudentGroupingStatus({ refreshSignal }: { refreshSignal: number }) {
  const { state, failure } = useStudentGrouping(refreshSignal);
  return <><ErrorBox error={failure} /><StudentGroupingNotice state={state} /></>;
}

function GroupingHeader({ title, refresh, busy }: { title: string; refresh: () => void; busy: boolean }) {
  const { t } = useLanguage();
  return <header className="page-heading page-hero">
    <div className="page-hero-copy"><h1 className="inline"><UsersRound size={26} aria-hidden="true" />{t(title)}</h1></div>
    <button className="secondary" disabled={busy} onClick={refresh}><RefreshCw size={16} aria-hidden="true" />{t("refresh")}</button>
  </header>;
}

export function StudentGroups() {
  const { t } = useLanguage();
  const { state, failure, refresh } = useStudentGrouping();
  const { busy, error, run } = useAction();
  const [submittedFrom, setSubmittedFrom] = useState<Grouping>();
  const [applied, setApplied] = useState(false);
  const groups = state?.groups.filter(group => group.id !== state.current_group_id) ?? [];
  const hasPending = state?.requests.some(request => request.status === "pending");
  const awaitingRefresh = Boolean(submittedFrom && submittedFrom === state);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    setSubmittedFrom(undefined);
    void run(async () => {
      const result = await api<{ status: string }>("/student-groups/transfers", "POST", {
        small_group_id: Number(values.get("small_group_id")),
        reason: String(values.get("reason") ?? "").trim(),
      });
      form.reset();
      setApplied(result.status === "approved");
      setSubmittedFrom(state);
      refresh();
    });
  }

  return <>
    <GroupingHeader title="studentGroups" refresh={refresh} busy={busy} />
    <ErrorBox error={failure} />
    {!state && !failure && <LoadingState />}
    {state?.enabled && <>
      <StudentGroupingNotice state={state} />
      {state.confirmed && <section className="panel">
        <h2>{t("rosterCurrentSubgroup")}</h2>
        {state.current_group_label && <p>{state.current_group_label}</p>}
        {!state.transfers_enabled && <p>{t("rosterTransfersClosed")}</p>}
        {state.transfers_enabled && state.current_group_id !== null && groups.length > 0 && !hasPending && !awaitingRefresh && <form className="form-stack" onSubmit={submit} aria-busy={busy}>
          <label>{t("rosterTransferTarget")}
            <select name="small_group_id" required defaultValue="">
              <option value="" disabled>{t("rosterSelectSubgroup")}</option>
              {groups.map(group => <option key={group.id} value={group.id}>{group.label}</option>)}
            </select>
          </label>
          <label>{t("rosterTransferReason")}<textarea name="reason" required maxLength={500} /></label>
          <button disabled={busy}>{t("rosterSubmitTransfer")}</button>
        </form>}
        {!state.current_group_label && !state.needs_subgroup && <p>{t("rosterNoSubgroups")}</p>}
        <ErrorBox error={error} />
        {awaitingRefresh && <p className="notice" role="status">{t(applied ? "rosterTransferApplied" : "rosterTransferSubmitted")}</p>}
      </section>}
      <section className="panel">
        <h2>{t("rosterTransferHistory")}</h2>
        {state.requests.length === 0 ? <p>{t("rosterNoTransfers")}</p> : <ul>
          {state.requests.map(request => <li key={request.id}>
            <div className="inline"><strong>{request.target_label}</strong><span className="badge">{t("rosterTransfer_" + request.status)}</span></div>
            <p>{request.reason}</p>
          </li>)}
        </ul>}
      </section>
    </>}
  </>;
}

function RosterImportReport({ report }: { report: ImportReport }) {
  const { t } = useLanguage();
  return <div className="notice" role="status">
    <p>{t("rosterImported")} {report.imported}</p>
    {([
      ["rosterImportErrors", report.errors],
      ["rosterImportWarnings", report.warnings],
    ] as const).map(([title, issues]) => issues.length > 0 && <div key={title}>
      <strong>{t(title)}</strong>
      <ul>{issues.map((issue, index) => <li key={index}>
        {issue.line > 0 && <>{t("rosterCsvLine")} {issue.line} · </>}
        {t(issue.code) === issue.code ? t("request_failed") : t(issue.code)}
      </li>)}</ul>
    </div>)}
  </div>;
}

export function saveRosterMode(enabled: boolean) {
  return api<{ enabled: boolean }>("/student-roster/mode", "PUT", { enabled });
}

/** Whether the admin confirms switching rosters away from `enabled`. */
export function confirmRosterMode(enabled: boolean, ask: (message: string) => boolean, t: (key: string) => string) {
  return ask(t(enabled ? "rosterModeOffConfirm" : "rosterModeOnConfirm"));
}

export function RosterModePanel({ enabled, busy, save }: { enabled: boolean; busy: boolean; save: (enabled: boolean) => void }) {
  const { t } = useLanguage();
  return <section className="panel">
    <h2>{t("rosterMode")}</h2>
    <p>{t(enabled ? "rosterModeOnHelp" : "rosterModeOffHelp")}</p>
    <button type="button" className={enabled ? "secondary" : undefined} disabled={busy} onClick={() => {
      if (confirmRosterMode(enabled, message => window.confirm(message), t)) save(!enabled);
    }}>{t(enabled ? "rosterModeTurnOff" : "rosterModeTurnOn")}</button>
  </section>;
}

function GroupingSettingsPanel({ settings, intakes, editable, busy, save }: {
  settings: GroupingSettings;
  intakes: RosterOptions["groups"];
  editable: boolean;
  busy: boolean;
  save: (values: GroupingValues) => void;
}) {
  const { t } = useLanguage();
  const yesNo = (value: boolean) => t(value ? "groupingYes" : "groupingNo");
  if (!editable) return <section className="panel">
    <h2>{t("groupingSettings")}</h2>
    <p>{t("groupingMode")}: <strong>{t("groupingMode_" + settings.grouping_mode)}</strong> · {t("groupingMaxSize")}: <strong>{settings.subgroup_max_size}</strong></p>
    {intakes.some(intake => settings.course_sizes[String(intake.id)]) && <p>{t("groupingCourseSizes")}: {intakes
      .filter(intake => settings.course_sizes[String(intake.id)])
      .map(intake => intake.group_code + " " + settings.course_sizes[String(intake.id)])
      .join(" · ")}</p>}
    <p>{t("groupingTransfersEnabled")}: <strong>{yesNo(settings.transfers_enabled)}</strong> · {t("groupingTransfersApproval")}: <strong>{yesNo(settings.transfers_need_approval)}</strong></p>
  </section>;
  return <section className="panel">
    <h2>{t("groupingSettings")}</h2>
    <p>{t("groupingSettingsHelp")}</p>
    <form className="form-stack" aria-busy={busy} onSubmit={event => {
      event.preventDefault();
      const values = new FormData(event.currentTarget);
      const course_sizes: Record<string, number> = {};
      for (const intake of intakes) {
        const value = String(values.get("size_" + intake.id) ?? "").trim();
        if (value) course_sizes[String(intake.id)] = Number(value);
      }
      save({
        grouping_mode: values.get("grouping_mode") === "manual" ? "manual" : "auto",
        subgroup_max_size: Number(values.get("subgroup_max_size")),
        course_sizes,
        transfers_enabled: values.get("transfers_enabled") === "on",
        transfers_need_approval: values.get("transfers_need_approval") === "on",
      });
    }}>
      <label>{t("groupingMode")}
        <select name="grouping_mode" defaultValue={settings.grouping_mode} disabled={busy}>
          <option value="auto">{t("groupingMode_auto")}</option>
          <option value="manual">{t("groupingMode_manual")}</option>
        </select>
      </label>
      <p>{t("groupingManualWaiting")}</p>
      <label>{t("groupingMaxSize")}
        <input name="subgroup_max_size" type="number" min={1} max={500} required defaultValue={settings.subgroup_max_size} disabled={busy} />
      </label>
      {intakes.length > 0 && <fieldset>
        <legend>{t("groupingCourseSizes")}</legend>
        <p>{t("groupingCourseSizesHelp")}</p>
        {intakes.map(intake => <label key={intake.id}>{intake.group_code}
          <input name={"size_" + intake.id} type="number" min={1} max={500} placeholder={String(settings.subgroup_max_size)}
            defaultValue={settings.course_sizes[String(intake.id)] ?? ""} disabled={busy} />
        </label>)}
      </fieldset>}
      <label className="inline"><input type="checkbox" name="transfers_enabled" defaultChecked={settings.transfers_enabled} disabled={busy} />{t("groupingTransfersEnabled")}</label>
      <label className="inline"><input type="checkbox" name="transfers_need_approval" defaultChecked={settings.transfers_need_approval} disabled={busy} />{t("groupingTransfersApproval")}</label>
      <button disabled={busy}>{t("groupingSave")}</button>
      {!settings.customized && <p>{t("groupingDefaults")}</p>}
    </form>
  </section>;
}

function SubgroupBoard({ intakes, admin, busy, run, changed, refreshSignal }: {
  intakes: RosterOptions["groups"];
  admin: boolean;
  refreshSignal: number;
  busy: boolean;
  run: (action: () => Promise<void>) => Promise<unknown> | void;
  changed: () => void;
}) {
  const { t } = useLanguage();
  const [intake, setIntake] = useState<number>();
  const [board, setBoard] = useState<Board>();
  const [failure, setFailure] = useState<unknown>(null);
  // The page's refresh signal also covers approvals, imports and settings saved elsewhere.
  const reload = changed;

  useEffect(() => {
    if (intake === undefined) return;
    let active = true;
    setFailure(null);
    void api<Board>("/student-roster/courses/" + intake + "/students")
      .then(data => { if (active) setBoard(data); })
      .catch(error => { if (active) setFailure(error); });
    return () => { active = false; };
  }, [intake, refreshSignal]);

  function move(student: number, subgroup: number) {
    void run(async () => {
      await api("/student-roster/students/" + student + "/subgroup", "POST", { small_group_id: subgroup });
      reload();
    });
  }

  function saveSubgroup(event: FormEvent<HTMLFormElement>, id?: number) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const form = event.currentTarget;
    void run(async () => {
      const body = { course_group_id: intake, label: String(values.get("label") ?? "").trim(), capacity: Number(values.get("capacity")) };
      await api("/admin/catalog/subgroups" + (id ? "/" + id : ""), id ? "PUT" : "POST", body);
      if (!id) form.reset();
      reload();
    });
  }

  function remove(id: number) {
    if (!window.confirm(t("groupingDeleteConfirm"))) return;
    void run(async () => {
      await api("/admin/catalog/subgroups/" + id, "DELETE");
      reload();
    });
  }

  const label = (id: number | null) => board?.subgroups.find(group => group.id === id)?.label;
  // Occupancy also counts roster seats held for students who have not registered yet.
  const reserved = (group: Board["subgroups"][number]) =>
    group.occupied - (board?.students.filter(student => student.small_group_id === group.id).length ?? 0);
  return <section className="panel">
    <h2>{t("groupingBoard")}</h2>
    <p>{t("groupingBoardHelp")}</p>
    <label>{t("rosterIntake")}
      <select value={intake ?? ""} onChange={event => { setBoard(undefined); setIntake(Number(event.currentTarget.value)); }}>
        <option value="" disabled>{t("rosterSelectIntake")}</option>
        {intakes.map(group => <option key={group.id} value={group.id}>{group.group_code}</option>)}
      </select>
    </label>
    <ErrorBox error={failure} />
    {intake !== undefined && !board && !failure && <LoadingState />}
    {board && <>
      <h3>{t("groupingSubgroups")}</h3>
      {board.subgroups.length === 0 && <p>{t("rosterNoSubgroups")}</p>}
      <ul>{board.subgroups.map(group => <li key={group.id}>
        <p><strong>{group.label}</strong> · {t("groupingOccupied")}: {group.occupied} / {group.limit}
          {reserved(group) > 0 && <> ({t("groupingReserved")}: {reserved(group)})</>}</p>
        {admin && <form className="inline" aria-busy={busy} onSubmit={event => saveSubgroup(event, group.id)}>
          <label>{t("groupingLabel")}<input name="label" required maxLength={50} defaultValue={group.label} disabled={busy} /></label>
          <label>{t("groupingCapacity")}<input name="capacity" type="number" min={1} max={2000} required defaultValue={group.capacity} disabled={busy} /></label>
          <button disabled={busy}>{t("groupingSave")}</button>
          <button type="button" className="secondary" disabled={busy || group.occupied > 0} onClick={() => remove(group.id)}>{t("groupingDelete")}</button>
        </form>}
      </li>)}</ul>
      {admin && <form className="inline" aria-busy={busy} onSubmit={event => saveSubgroup(event)}>
        <label>{t("groupingLabel")}<input name="label" required maxLength={50} disabled={busy} /></label>
        <label>{t("groupingCapacity")}<input name="capacity" type="number" min={1} max={2000} required disabled={busy} /></label>
        <button disabled={busy}>{t("groupingAddSubgroup")}</button>
      </form>}
      <h3>{t("groupingStudents")}</h3>
      {board.students.length === 0 ? <p>{t("groupingNoStudents")}</p> : <ul>
        {board.students.map(student => <li key={student.id} className="inline">
          <span><strong>{student.display_name || student.email}</strong> · {label(student.small_group_id) ?? t("groupingUnassigned")}</span>
          <select aria-label={t("rosterSelectSubgroup")} value={student.small_group_id ?? ""} disabled={busy || board.subgroups.length === 0}
            onChange={event => move(student.id, Number(event.currentTarget.value))}>
            <option value="" disabled>{t("rosterSelectSubgroup")}</option>
            {board.subgroups.map(group => <option key={group.id} value={group.id}>{group.label} ({group.occupied}/{group.limit})</option>)}
          </select>
        </li>)}
      </ul>}
    </>}
  </section>;
}

function EnrollmentForm({ enrollment, subgroups, busy, assign }: {
  enrollment: RosterRequests["enrollments"][number];
  subgroups: Subgroup[];
  busy: boolean;
  assign: (id: number, subgroup: number) => void;
}) {
  const { t } = useLanguage();
  return <form className="form-stack" onSubmit={event => {
    event.preventDefault();
    assign(enrollment.id, Number(new FormData(event.currentTarget).get("small_group_id")));
  }}>
    <label>{t("rosterSelectSubgroup")}
      <select name="small_group_id" required defaultValue="" disabled={busy || subgroups.length === 0}>
        <option value="" disabled>{t("rosterSelectSubgroup")}</option>
        {subgroups.map(group => <option key={group.id} value={group.id}>{group.label}</option>)}
      </select>
    </label>
    <button disabled={busy || subgroups.length === 0}>{t("rosterAssign")}</button>
    {subgroups.length === 0 && <p>{t("rosterNoSubgroups")}</p>}
  </form>;
}

export function StudentRoster({ role }: { role: "admin" | "dean" }) {
  const { t } = useLanguage();
  const dean = role === "dean";
  const [options, setOptions] = useState<RosterOptions>();
  const [requests, setRequests] = useState<RosterRequests>();
  const [failure, setFailure] = useState<unknown>(null);
  const [revision, setRevision] = useState(0);
  const [report, setReport] = useState<ImportReport>();
  const [selected, setSelected] = useState<number[]>([]);
  const { busy, error, run } = useAction();
  const refresh = () => setRevision(value => value + 1);

  useEffect(() => {
    let active = true;
    setFailure(null);
    void api<RosterOptions>("/student-roster/options")
      .then(data => {
        if (!active) return;
        setOptions(data);
        // The queue endpoint refuses requests while roster management is off.
        if (!data.enabled) return;
        return api<RosterRequests>("/student-roster/requests")
          .then(queue => { if (active) setRequests(queue); });
      })
      .catch(error => { if (active) setFailure(error); });
    return () => { active = false; };
  }, [revision]);

  function importRoster(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const file = values.get("csv");
    if (!(file instanceof File)) return;
    setReport(undefined);
    void run(async () => {
      const result = await api<ImportReport>("/student-roster/import", "POST", {
        term_id: Number(values.get("term_id")),
        csv: await file.text(),
      });
      setReport(result);
      refresh();
    });
  }

  function assign(id: number, subgroup: number) {
    void run(async () => {
      await api("/student-roster/enrollments/" + id, "POST", { small_group_id: subgroup });
      setRequests(data => data && { ...data, enrollments: data.enrollments.filter(row => row.id !== id) });
      refresh();
    });
  }

  function decide(approve: boolean) {
    if (!selected.length) return;
    void run(async () => {
      await api("/student-roster/transfers/decision", "POST", { ids: selected, approve });
      setRequests(data => data && { ...data, transfers: data.transfers.filter(row => !selected.includes(row.id)) });
      setSelected([]);
      refresh();
    });
  }

  function saveSettings(values: GroupingValues) {
    void run(async () => {
      const grouping = await api<GroupingSettings>("/student-roster/settings", "PUT", values);
      setOptions(data => data && { ...data, grouping });
    });
  }

  function saveMode(enabled: boolean) {
    void run(async () => {
      await saveRosterMode(enabled);
      setRequests(undefined);
      refresh();
    });
  }

  const cohortLabel = (id: number) => options?.groups.find(group => group.id === id)?.group_code ?? String(id);

  return <>
    <GroupingHeader title="studentRoster" refresh={refresh} busy={busy} />
    <ErrorBox error={failure} />
    <ErrorBox error={error} />
    {!options && !failure && <LoadingState />}
    {options && !dean && <RosterModePanel enabled={options.enabled} busy={busy} save={saveMode} />}
    {options?.enabled && <>
      <GroupingSettingsPanel key={JSON.stringify(options.grouping)} settings={options.grouping} intakes={options.groups} editable={!dean} busy={busy} save={saveSettings} />
      <SubgroupBoard intakes={options.groups} admin={!dean} busy={busy} run={run} changed={refresh} refreshSignal={revision} />
      <section className="panel">
        <h2>{t("rosterImport")}</h2>
        <p>{t("rosterCsvHelp")}</p>
        <p><code className="break-code">group_code,surname,given_name,patronymic,email</code></p>
        <form className="form-stack" onSubmit={importRoster} aria-busy={busy}>
          <label>{t("term_id")}
            <select name="term_id" defaultValue="" required>
              <option value="" disabled>{t("rosterSelectTerm")}</option>
              {options.terms.map(term => <option key={term.id} value={term.id}>{term.name}</option>)}
            </select>
          </label>
          <label>{t("rosterCsvFile")}<input type="file" name="csv" accept=".csv,text/csv" required /></label>
          <button disabled={busy || !options.terms.length}>{t("rosterImport")}</button>
        </form>
        {report && <RosterImportReport report={report} />}
      </section>
      {!requests && !failure && <LoadingState />}
      {requests && <>
        <section className="panel">
          <h2>{t("rosterEnrollments")}</h2>
          {requests.enrollments.length === 0 ? <p>{t("rosterNoEnrollments")}</p> : <ul>
            {requests.enrollments.map(enrollment => <li key={enrollment.id}>
              <p><strong>{enrollment.display_name}</strong> · {cohortLabel(enrollment.course_group_id)} · {enrollment.email}</p>
              <EnrollmentForm enrollment={enrollment} subgroups={options.subgroups.filter(group => group.course_group_id === enrollment.course_group_id)} busy={busy} assign={assign} />
            </li>)}
          </ul>}
        </section>
        <section className="panel">
          <h2>{t("rosterTransferQueue")}</h2>
          {requests.transfers.length === 0 ? <p>{t("rosterNoTransfers")}</p> : <>
            <ul>{requests.transfers.map(request => <li key={request.id}>
              <label className="inline">
                <input type="checkbox" checked={selected.includes(request.id)} disabled={busy}
                  onChange={event => {
                    const checked = event.currentTarget.checked;
                    setSelected(ids => checked ? [...ids, request.id] : ids.filter(id => id !== request.id));
                  }} />
                <span>{request.display_name} · {cohortLabel(request.course_group_id)} · {request.target_label}</span>
              </label>
              <p>{request.reason}</p>
            </li>)}</ul>
            <div className="actions">
              <button type="button" disabled={busy || !selected.length} onClick={() => decide(true)}>{t("rosterApproveSelected")}</button>
              <button type="button" className="secondary" disabled={busy || !selected.length} onClick={() => decide(false)}>{t("rosterRejectSelected")}</button>
            </div>
          </>}
        </section>
      </>}
    </>}
  </>;
}
