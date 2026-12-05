import { useState, type FormEvent } from "react";

import { ApiError } from "../../api/client";
import { Empty, ErrorState, Field, Skeleton, formatDate } from "../../components/ui";
import { ConversionNote, ConvertedHint } from "../currency/CurrencyControls";
import { useMoney } from "../currency/money";
import { SENIORITIES, useRoles, type Seniority } from "../estimate/api";
import { useRateCard, useRateCardAction, useRateCards, type RateCardDetail } from "./api";

interface LineDraft {
  role_key: string;
  seniority: Seniority;
  hourly_rate: string;
}

function DraftEditor({
  card,
  onSave,
  pending,
}: {
  card: RateCardDetail;
  onSave: (body: object) => void;
  pending: boolean;
}) {
  const roles = useRoles().data?.items ?? [];
  const [lines, setLines] = useState<LineDraft[]>(() =>
    card.lines.map((l) => ({
      role_key: l.role_key,
      seniority: l.seniority,
      hourly_rate: l.hourly_rate,
    })),
  );
  const update = (i: number, patch: Partial<LineDraft>) =>
    setLines((ls) => ls.map((l, j) => (j === i ? { ...l, ...patch } : l)));
  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    onSave({
      name: String(f.get("name")).trim(),
      currency: String(f.get("currency")).trim().toUpperCase(),
      effective_from: String(f.get("effective_from")),
      lines: lines.map((l) => ({ ...l, hourly_rate: l.hourly_rate.trim() })),
    });
  };
  return (
    <form onSubmit={submit} aria-label="Edit draft rate card">
      <div className="form-grid">
        <Field label="Name">
          <input name="name" defaultValue={card.name} required maxLength={120} />
        </Field>
        <Field label="Currency">
          <input
            name="currency"
            defaultValue={card.currency}
            required
            pattern="[A-Za-z]{3}"
            size={4}
          />
        </Field>
        <Field label="Effective from">
          <input name="effective_from" type="date" defaultValue={card.effective_from} required />
        </Field>
      </div>
      <table className="table">
        <thead>
          <tr>
            <th>Role</th>
            <th>Seniority</th>
            <th>Hourly rate ({card.currency})</th>
            <th>
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {lines.map((l, i) => (
            <tr key={i}>
              <td>
                <select
                  aria-label={`Role of line ${i + 1}`}
                  value={l.role_key}
                  onChange={(e) => update(i, { role_key: e.target.value })}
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
                  aria-label={`Seniority of line ${i + 1}`}
                  value={l.seniority}
                  onChange={(e) => update(i, { seniority: e.target.value as Seniority })}
                >
                  {SENIORITIES.map((s) => (
                    <option key={s}>{s}</option>
                  ))}
                </select>
              </td>
              <td>
                <input
                  aria-label={`Rate of line ${i + 1}`}
                  inputMode="decimal"
                  value={l.hourly_rate}
                  size={8}
                  onChange={(e) => update(i, { hourly_rate: e.target.value })}
                />
                <ConvertedHint value={l.hourly_rate} currency={card.currency} />
              </td>
              <td>
                <button
                  type="button"
                  aria-label={`Remove line ${i + 1}`}
                  onClick={() => setLines((ls) => ls.filter((_, j) => j !== i))}
                >
                  ✕
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="actions">
        <button
          type="button"
          disabled={!roles.length}
          onClick={() =>
            setLines((ls) => [
              ...ls,
              { role_key: roles[0]?.role_key ?? "", seniority: "mid", hourly_rate: "" },
            ])
          }
        >
          Add line
        </button>
        <button type="submit" className="primary" disabled={pending}>
          Save draft
        </button>
      </div>
    </form>
  );
}

function CardDetail({ id, onSelect }: { id: string; onSelect: (id: string | null) => void }) {
  const query = useRateCard(id);
  const action = useRateCardAction((card) => onSelect(card ? card.id : null));
  const money = useMoney();
  if (query.isPending) return <Skeleton rows={5} />;
  if (query.isError) return <ErrorState error={query.error} onRetry={() => query.refetch()} />;
  const card = query.data;
  const err = action.error instanceof ApiError ? action.error : null;
  return (
    <div className="card">
      <div className="page-head">
        <h2>{card.version_label}</h2>
        <span className={`badge badge-rc-${card.status}`}>{card.status}</span>
        {card.is_sample && <span className="badge">sample / demo rates</span>}
      </div>
      <p className="muted small">
        {card.currency} · effective {card.effective_from}
        {card.approved_at && ` · approved ${formatDate(card.approved_at)}`}
        {card.retired_at && ` · retired ${formatDate(card.retired_at)}`}
      </p>
      <ConversionNote currency={card.currency} />
      {card.notes && <p className="small">{card.notes}</p>}
      {err && (
        <div role="alert" className="error-box">
          {err.status === 412
            ? "This rate card was changed by someone else. Reload and try again."
            : err.message}
          {err.status === 412 && (
            <button
              type="button"
              onClick={() => {
                action.reset();
                void query.refetch();
              }}
            >
              Reload
            </button>
          )}
        </div>
      )}
      {card.status === "draft" ? (
        <DraftEditor
          key={card.version}
          card={card}
          pending={action.isPending}
          onSave={(body) => action.mutate({ kind: "update", card, body })}
        />
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Role</th>
              <th>Seniority</th>
              <th>Hourly rate ({money.shown(card.currency)})</th>
            </tr>
          </thead>
          <tbody>
            {card.lines.map((l) => (
              <tr key={`${l.role_key}:${l.seniority}`}>
                <td>{l.role_key}</td>
                <td>{l.seniority}</td>
                <td>{money.format(l.hourly_rate, card.currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="actions">
        {card.status === "draft" && (
          <>
            <button
              type="button"
              className="primary"
              disabled={action.isPending}
              onClick={() => action.mutate({ kind: "approve", card })}
            >
              Approve
            </button>
            <button
              type="button"
              disabled={action.isPending}
              onClick={() => action.mutate({ kind: "delete", card })}
            >
              Delete draft
            </button>
          </>
        )}
        {card.status === "approved" && (
          <button
            type="button"
            disabled={action.isPending}
            onClick={() => action.mutate({ kind: "retire", card })}
          >
            Retire
          </button>
        )}
        <button
          type="button"
          disabled={action.isPending}
          onClick={() => action.mutate({ kind: "new-version", card })}
        >
          New version
        </button>
      </div>
    </div>
  );
}

export default function RateCardsPage() {
  const list = useRateCards();
  const [selected, setSelected] = useState<string | null>(null);
  const create = useRateCardAction((card) => setSelected(card?.id ?? null));

  const newDraft = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    create.mutate({
      kind: "create",
      body: {
        name: String(f.get("name")).trim(),
        currency: String(f.get("currency")).trim().toUpperCase(),
        effective_from: String(f.get("effective_from")),
        notes: "",
        lines: [],
      },
    });
  };

  return (
    <section>
      <h1>Rate cards</h1>
      <p className="muted">
        Only one rate card is approved at a time; approving a draft retires the previous one.
        Estimates without an approved rate card show “Commercial estimate pending”.
      </p>
      {list.isPending ? (
        <Skeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} onRetry={() => list.refetch()} />
      ) : list.data.items.length === 0 ? (
        <Empty>No rate cards yet.</Empty>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Rate card</th>
              <th>Status</th>
              <th>Currency</th>
              <th>Effective</th>
            </tr>
          </thead>
          <tbody>
            {list.data.items.map((c) => (
              <tr key={c.id} className={c.id === selected ? "selected" : undefined}>
                <td>
                  <button type="button" className="link" onClick={() => setSelected(c.id)}>
                    {c.version_label}
                  </button>
                  {c.is_sample && <span className="badge">sample</span>}
                </td>
                <td>
                  <span className={`badge badge-rc-${c.status}`}>{c.status}</span>
                </td>
                <td>{c.currency}</td>
                <td>{c.effective_from}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <form className="inline-form" onSubmit={newDraft} aria-label="New rate card">
        <input
          name="name"
          aria-label="New rate card name"
          placeholder="Name"
          required
          maxLength={120}
        />
        <input
          name="currency"
          aria-label="New rate card currency"
          defaultValue="USD"
          required
          size={4}
          pattern="[A-Za-z]{3}"
        />
        <input
          name="effective_from"
          type="date"
          aria-label="New rate card effective from"
          defaultValue={new Date().toISOString().slice(0, 10)}
          required
        />
        <button type="submit" disabled={create.isPending}>
          New draft
        </button>
      </form>
      {create.error && <ErrorState error={create.error} />}
      {selected && <CardDetail key={selected} id={selected} onSelect={setSelected} />}
    </section>
  );
}
