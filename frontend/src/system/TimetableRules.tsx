import { useEffect, useState } from "react";
import { SlidersHorizontal } from "lucide-react";
import { api } from "./api";
import { ErrorBox, LoadingState, useAction } from "./common";
import { useLanguage } from "./i18n";

type Priority = "must" | "try";
type Rule = { limit: number; priority: Priority } | null;
type RuleName = "group_daily_max" | "teacher_daily_max" | "max_gap";
type Rules = Record<RuleName, Rule>;

export const RULES: { name: RuleName; min: number; max: number; fallback: number }[] = [
  { name: "group_daily_max", min: 1, max: 24, fallback: 4 },
  { name: "teacher_daily_max", min: 1, max: 24, fallback: 4 },
  { name: "max_gap", min: 0, max: 23, fallback: 1 },
];

/** Reads the form into the request body: a rule that is switched off is left out. */
export function rulesFromForm(values: FormData) {
  const body: Partial<Record<RuleName, { limit: number; priority: Priority }>> = {};
  for (const rule of RULES) {
    if (values.get(rule.name + "_on") !== "on") continue;
    body[rule.name] = {
      limit: Number(values.get(rule.name + "_limit")),
      priority: values.get(rule.name + "_priority") === "try" ? "try" : "must",
    };
  }
  return body;
}

export function TimetableRules() {
  const { t } = useLanguage();
  const [rules, setRules] = useState<Rules>();
  const [loadError, setLoadError] = useState<unknown>(null);
  const [saved, setSaved] = useState(false);
  // Checkbox state per rule while editing; unset means "as saved".
  const [enabled, setEnabled] = useState<Partial<Record<RuleName, boolean>>>({});
  const { busy, error, run } = useAction();

  useEffect(() => {
    let active = true;
    void api<Rules>("/admin/timetable-rules")
      .then(data => { if (active) setRules(data); })
      .catch(failure => { if (active) setLoadError(failure); });
    return () => { active = false; };
  }, []);

  const heading = <header className="page-heading page-hero">
    <div className="page-hero-copy"><h1 className="inline"><SlidersHorizontal size={26} aria-hidden="true" />{t("timetableRules")}</h1></div>
  </header>;
  if (loadError) return <>{heading}<ErrorBox error={loadError} /></>;
  if (!rules) return <>{heading}<LoadingState /></>;
  return <>
    {heading}
    <section className="panel">
      <h2>{t("timetableRulesLimits")}</h2>
      <p>{t("timetableRulesHelp")}</p>
      <form key={JSON.stringify(rules)} className="form-stack" aria-busy={busy} onSubmit={event => {
        event.preventDefault();
        const body = rulesFromForm(new FormData(event.currentTarget));
        setSaved(false);
        void run(async () => {
          setRules(await api<Rules>("/admin/timetable-rules", "PUT", body));
          setEnabled({});
          setSaved(true);
        });
      }}>
        {RULES.map(rule => {
          const current = rules[rule.name];
          const on = enabled[rule.name] ?? current !== null;
          return <fieldset key={rule.name}>
            <legend>{t("timetableRule_" + rule.name)}</legend>
            <p>{t("timetableRuleHelp_" + rule.name)}</p>
            <label className="inline">
              <input type="checkbox" name={rule.name + "_on"} checked={on} disabled={busy}
                onChange={event => setEnabled(state => ({ ...state, [rule.name]: event.target.checked }))} />
              {t("timetableRuleOn")}
            </label>
            <label>{t("timetableRuleLimit_" + rule.name)}
              {/* A rule that is off is not sent, so its limit is neither required nor editable. */}
              <input name={rule.name + "_limit"} type="number" min={rule.min} max={rule.max} required={on}
                defaultValue={current?.limit ?? rule.fallback} disabled={busy || !on} />
            </label>
            <label>{t("timetableRulePriority")}
              <select name={rule.name + "_priority"} defaultValue={current?.priority ?? "must"} disabled={busy || !on}>
                <option value="must">{t("timetableRulePriority_must")}</option>
                <option value="try">{t("timetableRulePriority_try")}</option>
              </select>
            </label>
          </fieldset>;
        })}
        <button disabled={busy}>{t("timetableRulesSave")}</button>
        {saved && <p role="status">{t("timetableRulesSaved")}</p>}
        <ErrorBox error={error} />
      </form>
    </section>
    <section className="panel">
      <h2>{t("timetableRulesElsewhere")}</h2>
      <ul>
        <li>{t("timetableRulesElsewhere_calendar")}</li>
        <li>{t("timetableRulesElsewhere_availability")}</li>
        <li>{t("timetableRulesElsewhere_rooms")}</li>
      </ul>
    </section>
  </>;
}
