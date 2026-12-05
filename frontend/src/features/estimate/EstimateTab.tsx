import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { useParams } from "react-router";

import { ApiError } from "../../api/client";
import { Empty, ErrorState, Skeleton } from "../../components/ui";
import { isTerminal, useJobProgress } from "../../hooks/useJobProgress";
import { useCan } from "../auth/session";
import { ConversionNote, ConvertedHint } from "../currency/CurrencyControls";
import { useMoney } from "../currency/money";
import {
  SENIORITIES,
  dirtyFields,
  estimateKeys,
  formatNumber,
  useCurrentEstimate,
  useDraftEstimate,
  useEstimateWrite,
  useRoles,
  type EstimateDetail,
  type EstimateWrite,
  type RoleOut,
  type TaskOut,
  type TaskUpdate,
} from "./api";

type Write = (write: EstimateWrite) => void;
type Editable = Pick<
  TaskOut,
  | "code"
  | "name"
  | "phase"
  | "role_key"
  | "seniority"
  | "effort_low_hours"
  | "effort_likely_hours"
  | "effort_high_hours"
  | "depends_on"
>;

function DraftButton({ prospectId, label }: { prospectId: string; label: string }) {
  const client = useQueryClient();
  const draft = useDraftEstimate(prospectId);
  const [jobId, setJobId] = useState<string | null>(null);
  const job = useJobProgress(jobId, (done) => {
    if (done.status === "succeeded") {
      void client.invalidateQueries({ queryKey: estimateKeys.current(prospectId) });
    }
  });
  const running = !!jobId && !isTerminal(job.data);
  return (
    <div className="draft-box">
      <button
        type="button"
        className="primary"
        disabled={draft.isPending || running}
        onClick={() => draft.mutate("auto", { onSuccess: (r) => setJobId(r.job_id) })}
      >
        {label}
      </button>
      {running && (
        <span role="status" className="muted">
          Drafting… {job.data?.progress_percent ?? 0}% {job.data?.current_stage ?? "queued"}
          <progress max={100} value={job.data?.progress_percent ?? 0} />
        </span>
      )}
      {job.data?.status === "failed" && (
        <p role="alert" className="field-error">
          Drafting failed: {job.data.safe_error_message ?? job.data.safe_error_code}
        </p>
      )}
      {draft.error && <ErrorState error={draft.error} />}
    </div>
  );
}

function hoursOk(v: string) {
  return v.trim() !== "" && !Number.isNaN(Number(v));
}

function TaskRow({
  task,
  roles,
  canEdit,
  onSave,
  onDelete,
}: {
  task: TaskOut;
  roles: RoleOut[];
  canEdit: boolean;
  onSave: (taskId: string, body: TaskUpdate) => void;
  onDelete: (taskId: string) => void;
}) {
  const [edits, setEdits] = useState<Partial<Editable>>({});
  const saved: Editable = task;
  const value = <K extends keyof Editable>(k: K): Editable[K] => edits[k] ?? saved[k];
  const set = <K extends keyof Editable>(k: K, v: Editable[K]) =>
    setEdits((e) => ({ ...e, [k]: v }));
  // Drop local edits the server now holds, keep the rest (still dirty).
  const pending = dirtyFields(saved, edits);
  if (Object.keys(pending).length !== Object.keys(edits).length) setEdits(pending);

  const save = () => {
    const body = dirtyFields(saved, edits);
    for (const k of ["effort_low_hours", "effort_likely_hours", "effort_high_hours"] as const) {
      if (k in body && !hoursOk(String(body[k]))) return;
    }
    if (Object.keys(body).length) onSave(task.id, body as TaskUpdate);
  };
  const input = (k: "code" | "name" | "phase", label: string, size?: number) => (
    <input
      aria-label={`${label} for ${task.code}`}
      value={value(k)}
      size={size}
      disabled={!canEdit}
      onChange={(e) => set(k, e.target.value)}
      onBlur={save}
    />
  );
  const hours = (
    k: "effort_low_hours" | "effort_likely_hours" | "effort_high_hours",
    label: string,
  ) => (
    <input
      className="num"
      inputMode="decimal"
      aria-label={`${label} hours for ${task.code}`}
      value={value(k)}
      disabled={!canEdit}
      onChange={(e) => set(k, e.target.value)}
      onBlur={save}
    />
  );
  return (
    <tr>
      <td>{input("code", "Code", 6)}</td>
      <td>{input("name", "Name", 28)}</td>
      <td>{input("phase", "Phase", 14)}</td>
      <td>
        <select
          aria-label={`Role for ${task.code}`}
          value={value("role_key")}
          disabled={!canEdit}
          onChange={(e) => set("role_key", e.target.value)}
          onBlur={save}
        >
          {roles.map((r) => (
            <option key={r.role_key} value={r.role_key}>
              {r.name}
            </option>
          ))}
        </select>
      </td>
      <td>
        <select
          aria-label={`Seniority for ${task.code}`}
          value={value("seniority")}
          disabled={!canEdit}
          onChange={(e) => set("seniority", e.target.value as Editable["seniority"])}
          onBlur={save}
        >
          {SENIORITIES.map((s) => (
            <option key={s}>{s}</option>
          ))}
        </select>
      </td>
      <td>{hours("effort_low_hours", "Low")}</td>
      <td>{hours("effort_likely_hours", "Likely")}</td>
      <td>{hours("effort_high_hours", "High")}</td>
      <td>
        <input
          aria-label={`Depends on for ${task.code}`}
          value={value("depends_on").join(", ")}
          size={10}
          disabled={!canEdit}
          onChange={(e) =>
            set(
              "depends_on",
              e.target.value
                .split(",")
                .map((s) => s.trim())
                .filter(Boolean),
            )
          }
          onBlur={save}
        />
      </td>
      <td>
        {canEdit && (
          <button
            type="button"
            aria-label={`Delete ${task.code}`}
            onClick={() => onDelete(task.id)}
          >
            ✕
          </button>
        )}
      </td>
    </tr>
  );
}

function AddTask({
  estimate,
  roles,
  write,
}: {
  estimate: EstimateDetail;
  roles: RoleOut[];
  write: Write;
}) {
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const get = (k: string) => String(f.get(k) ?? "").trim();
    write({
      path: "/tasks",
      method: "POST",
      json: {
        code: get("code"),
        name: get("name"),
        phase: get("phase"),
        category: "custom_development",
        role_key: get("role_key"),
        seniority: get("seniority"),
        effort_low_hours: get("low"),
        effort_likely_hours: get("likely"),
        effort_high_hours: get("high"),
        depends_on: [],
      },
    });
    e.currentTarget.reset();
  };
  return (
    <form className="inline-form" onSubmit={submit} aria-label="Add task">
      <input name="code" aria-label="New task code" placeholder="Code" required size={6} />
      <input name="name" aria-label="New task name" placeholder="Task name" required />
      <input
        name="phase"
        aria-label="New task phase"
        defaultValue={estimate.tasks[0]?.phase ?? "core_implementation"}
        required
        size={14}
      />
      <select name="role_key" aria-label="New task role">
        {roles.map((r) => (
          <option key={r.role_key} value={r.role_key}>
            {r.name}
          </option>
        ))}
      </select>
      <select name="seniority" aria-label="New task seniority" defaultValue="mid">
        {SENIORITIES.map((s) => (
          <option key={s}>{s}</option>
        ))}
      </select>
      <input name="low" aria-label="New task low hours" placeholder="Low h" required size={4} />
      <input
        name="likely"
        aria-label="New task likely hours"
        placeholder="Likely h"
        required
        size={4}
      />
      <input name="high" aria-label="New task high hours" placeholder="High h" required size={4} />
      <button type="submit">Add task</button>
    </form>
  );
}

function Scenarios({ estimate }: { estimate: EstimateDetail }) {
  const { result } = estimate;
  const { format } = useMoney();
  return (
    <div className="scenarios">
      {result.scenarios.map((s) => (
        <section
          key={s.name}
          className={`card scenario scenario-${s.name}`}
          aria-label={`${s.name} scenario`}
        >
          <h3>{s.name.charAt(0).toUpperCase() + s.name.slice(1)}</h3>
          <p className="scenario-total">{format(s.total, result.currency)}</p>
          <dl className="facts">
            <dt>Effort</dt>
            <dd>
              {formatNumber(s.effort_hours)} h · {formatNumber(s.person_days)} person-days
            </dd>
            <dt>Duration</dt>
            <dd>{s.duration_weeks} weeks</dd>
            <dt>Labour</dt>
            <dd>{format(s.labour_cost, result.currency)}</dd>
            <dt>Third-party</dt>
            <dd>{format(s.third_party_cost, result.currency)}</dd>
            <dt>Contingency</dt>
            <dd>
              {formatNumber(Number(s.contingency_pct) * 100)}% ·{" "}
              {format(s.contingency_amount, result.currency)}
            </dd>
            <dt>Discount</dt>
            <dd>{format(s.discount_amount, result.currency)}</dd>
          </dl>
        </section>
      ))}
    </div>
  );
}

function Timeline({ estimate }: { estimate: EstimateDetail }) {
  const phases = estimate.result.phases;
  if (!phases.length) return null;
  const weeks = Math.max(...phases.map((p) => p.end_week)) + 1;
  return (
    <div
      className="timeline"
      style={{ gridTemplateColumns: `12rem repeat(${weeks}, minmax(1.2rem, 1fr))` }}
    >
      {phases.map((p) => (
        <div key={p.key} className="timeline-row">
          <span
            className="timeline-label"
            title={p.depends_on.length ? `After ${p.depends_on.join(", ")}` : ""}
          >
            {p.name}
          </span>
          <span
            className="timeline-bar"
            style={{ gridColumn: `${p.start_week + 2} / ${p.end_week + 3}` }}
            aria-label={`${p.name}: week ${p.start_week + 1} to ${p.end_week + 1}`}
          />
        </div>
      ))}
      <span className="muted small timeline-axis">
        {weeks} week{weeks === 1 ? "" : "s"} (base scenario)
      </span>
    </div>
  );
}

function CommercialLines({
  estimate,
  canEdit,
  write,
}: {
  estimate: EstimateDetail;
  canEdit: boolean;
  write: Write;
}) {
  const currency = estimate.result.currency;
  const { format } = useMoney();
  const [amount, setAmount] = useState("");
  const [kind, setKind] = useState("percent");
  const [discount, setDiscount] = useState("");
  const addCost = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    write({
      path: "/third-party-costs",
      method: "POST",
      json: {
        description: String(f.get("description")).trim(),
        amount: String(f.get("amount")).trim(),
        recurring: f.get("recurring") === "on",
      },
    });
    e.currentTarget.reset();
    setAmount("");
  };
  const addDiscount = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const raw = Number(String(f.get("value")).trim());
    write({
      path: "/discounts",
      method: "POST",
      json: {
        description: String(f.get("description")).trim(),
        kind,
        value: kind === "percent" ? (raw / 100).toFixed(4) : raw.toFixed(2),
      },
    });
    e.currentTarget.reset();
    setKind("percent");
    setDiscount("");
  };
  return (
    <div className="two-col">
      <div>
        <h3>Third-party costs</h3>
        <ul className="lines">
          {estimate.third_party_costs.map((c) => (
            <li key={c.id}>
              {c.description}: {format(c.amount, c.currency)}
              {c.recurring && <span className="badge">recurring, excluded</span>}
              {canEdit && (
                <button
                  type="button"
                  aria-label={`Remove ${c.description}`}
                  onClick={() => write({ path: `/third-party-costs/${c.id}`, method: "DELETE" })}
                >
                  ✕
                </button>
              )}
            </li>
          ))}
          {!estimate.third_party_costs.length && <li className="muted">None</li>}
        </ul>
        {canEdit && (
          <form className="inline-form" onSubmit={addCost}>
            <input
              name="description"
              aria-label="Cost description"
              placeholder="Description"
              required
            />
            <input
              name="amount"
              aria-label={`Amount (${currency})`}
              placeholder={`Amount (${currency})`}
              required
              size={14}
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
            />
            <ConvertedHint value={amount} currency={currency} />
            <label>
              <input type="checkbox" name="recurring" /> Recurring
            </label>
            <button type="submit">Add cost</button>
          </form>
        )}
      </div>
      <div>
        <h3>Discounts</h3>
        <ul className="lines">
          {estimate.discounts.map((d) => (
            <li key={d.id}>
              {d.description}:{" "}
              {d.kind === "percent"
                ? `${formatNumber(Number(d.value) * 100)}%`
                : format(d.value, currency)}
              {canEdit && (
                <button
                  type="button"
                  aria-label={`Remove ${d.description}`}
                  onClick={() => write({ path: `/discounts/${d.id}`, method: "DELETE" })}
                >
                  ✕
                </button>
              )}
            </li>
          ))}
          {!estimate.discounts.length && <li className="muted">None</li>}
        </ul>
        {canEdit && (
          <form className="inline-form" onSubmit={addDiscount}>
            <input
              name="description"
              aria-label="Discount description"
              placeholder="Description"
              required
            />
            <select
              name="kind"
              aria-label="Discount type"
              value={kind}
              onChange={(e) => setKind(e.target.value)}
            >
              <option value="percent">%</option>
              <option value="amount">{currency}</option>
            </select>
            <input
              name="value"
              aria-label="Discount value"
              placeholder="Value"
              required
              size={6}
              value={discount}
              onChange={(e) => setDiscount(e.target.value)}
            />
            {kind === "amount" && <ConvertedHint value={discount} currency={currency} />}
            <button type="submit">Add discount</button>
          </form>
        )}
      </div>
    </div>
  );
}

export default function EstimateTab() {
  const { id = "" } = useParams();
  const query = useCurrentEstimate(id);
  const roles = useRoles();
  const client = useQueryClient();
  const mutation = useEstimateWrite(id);
  const canEditPermission = useCan("estimate:edit");
  const { format } = useMoney();

  if (query.isPending) return <Skeleton rows={6} />;
  if (query.isError) {
    const err = query.error;
    if (err instanceof ApiError && err.code === "estimate_not_found") {
      return (
        <section>
          <h2>Estimate</h2>
          <Empty>
            <p>
              No estimate yet. Drafting builds a work breakdown from the analysed requirements (or
              the standard phase template) and calculates effort, timeline and price.
            </p>
            {canEditPermission && <DraftButton prospectId={id} label="Draft estimate" />}
          </Empty>
        </section>
      );
    }
    return <ErrorState error={err} onRetry={() => query.refetch()} />;
  }

  const estimate = query.data;
  const { result } = estimate;
  const canEdit = canEditPermission && estimate.state === "current";
  const roleList = roles.data?.items ?? [];
  const write: Write = (w) => {
    // Always send the latest cached version, so consecutive autosaves do not conflict.
    const latest = client.getQueryData<EstimateDetail>(estimateKeys.current(id)) ?? estimate;
    mutation.mutate({ estimate: latest, write: w });
  };
  const apiError = mutation.error instanceof ApiError ? mutation.error : null;
  const stale = apiError?.status === 412;
  const pending = result.status === "commercial_estimate_pending";

  return (
    <section className="estimate">
      <div className="page-head">
        <h2>
          Estimate v{estimate.version_number} <span className="badge">{estimate.source}</span>
        </h2>
        <span className="muted small">
          {result.rate_card_version ? `Rate card: ${result.rate_card_version}` : "No rate card"} ·
          estimator {result.estimator_version} ·{" "}
          {mutation.isPending ? "Saving…" : "All changes saved"}
        </span>
        {canEdit && (
          <div className="actions">
            <button
              type="button"
              disabled={mutation.isPending}
              onClick={() => write({ path: "/recalculate", method: "POST" })}
            >
              Recalculate
            </button>
            <DraftButton prospectId={id} label="Redraft" />
          </div>
        )}
      </div>
      {pending && (
        <div role="status" className="pending-banner">
          <strong>Commercial estimate pending.</strong> No approved rate card covers every role in
          this work breakdown, so prices are not shown. Effort and timeline are still calculated; an
          admin must approve a rate card, then recalculate.
        </div>
      )}
      {estimate.rate_card_outdated && !stale && (
        <div role="status" className="notice">
          The approved rate card has changed since this estimate was calculated. Recalculate to
          apply it.
        </div>
      )}
      {stale && (
        <div role="alert" className="error-box">
          This estimate was changed by someone else. Reload to see the latest version.{" "}
          <button
            type="button"
            onClick={() => {
              mutation.reset();
              void query.refetch();
            }}
          >
            Reload
          </button>
        </div>
      )}
      {apiError && !stale && (
        <div role="alert" className="error-box">
          Could not save: {apiError.message}
          {apiError.requestId && (
            <span className="muted small"> (Reference: {apiError.requestId})</span>
          )}
        </div>
      )}

      <ConversionNote currency={result.currency} />
      <Scenarios estimate={estimate} />

      <h3>Work breakdown ({estimate.tasks.length} tasks)</h3>
      <div className="table-scroll">
        <table className="table wbs">
          <thead>
            <tr>
              <th>Code</th>
              <th>Task</th>
              <th>Phase</th>
              <th>Role</th>
              <th>Seniority</th>
              <th>Low h</th>
              <th>Likely h</th>
              <th>High h</th>
              <th>Depends on</th>
              <th>
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {estimate.tasks.map((t) => (
              <TaskRow
                key={t.id}
                task={t}
                roles={roleList}
                canEdit={canEdit && !stale}
                onSave={(taskId, body) =>
                  write({ path: `/tasks/${taskId}`, method: "PATCH", json: body })
                }
                onDelete={(taskId) => write({ path: `/tasks/${taskId}`, method: "DELETE" })}
              />
            ))}
          </tbody>
        </table>
      </div>
      {canEdit && !stale && <AddTask estimate={estimate} roles={roleList} write={write} />}

      <h3>Team and cost by role</h3>
      <table className="table">
        <thead>
          <tr>
            <th>Role</th>
            <th>Seniority</th>
            <th>Headcount</th>
            <th>Hours</th>
            <th>Person-days</th>
            <th>Rate</th>
            <th>Cost</th>
          </tr>
        </thead>
        <tbody>
          {result.roles.map((r) => (
            <tr key={`${r.role_key}:${r.seniority}`}>
              <td>{r.role_name}</td>
              <td>{r.seniority}</td>
              <td>{formatNumber(r.headcount)}</td>
              <td>{formatNumber(r.hours)}</td>
              <td>{formatNumber(r.person_days)}</td>
              <td>{format(r.hourly_rate, result.currency)}</td>
              <td>{format(r.cost, result.currency)}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h3>Timeline</h3>
      <Timeline estimate={estimate} />

      <CommercialLines estimate={estimate} canEdit={canEdit && !stale} write={write} />

      <h3>Assumptions and exclusions</h3>
      <ul className="small">
        {result.assumptions.map((a) => (
          <li key={a}>{a}</li>
        ))}
        {result.exclusions.map((x) => (
          <li key={x}>Excluded: {x}</li>
        ))}
        <li>{result.tax_note}</li>
      </ul>
      <p className="muted small">Input hash {result.input_hash.slice(0, 12)}…</p>
    </section>
  );
}
