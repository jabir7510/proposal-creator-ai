import { zodResolver } from "@hookform/resolvers/zod";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { Link, useParams } from "react-router";
import { z } from "zod";

import { ApiError } from "../../api/client";
import type { ProspectStatus } from "../../api/types";
import {
  ErrorState,
  Field,
  Skeleton,
  StatusBadge,
  formatDate,
  statusLabel,
} from "../../components/ui";
import { useCan } from "../auth/session";
import { useAddContact, useLead, useUpdateLead } from "./api";
import { blankToNull, LeadForm, type LeadValues } from "./LeadForm";

const MANUAL_STATUSES: ProspectStatus[] = [
  "new",
  "qualified",
  "closed_won",
  "closed_lost",
  "archived",
];

const contactSchema = z.object({
  name: z.string().trim().min(1, "Name is required").max(200),
  email: z.string().trim().email("Enter a valid email"),
  title: z.string().trim().max(200).optional(),
});

function AddContact({ leadId }: { leadId: string }) {
  const add = useAddContact(leadId);
  const { register, handleSubmit, formState, reset } = useForm<z.infer<typeof contactSchema>>({
    resolver: zodResolver(contactSchema),
  });
  const api = add.error instanceof ApiError ? add.error : null;
  return (
    <form
      className="inline-form"
      noValidate
      onSubmit={handleSubmit((v) =>
        add.mutate(
          { name: v.name, email: v.email, title: blankToNull(v.title), is_primary: false },
          { onSuccess: () => reset() },
        ),
      )}
    >
      <Field label="Name" error={formState.errors.name?.message}>
        <input {...register("name")} />
      </Field>
      <Field label="Email" error={formState.errors.email?.message ?? api?.fieldErrors.email}>
        <input type="email" {...register("email")} />
      </Field>
      <Field label="Title">
        <input {...register("title")} />
      </Field>
      <button type="submit" disabled={add.isPending}>
        Add contact
      </button>
      {api && api.status !== 422 && (
        <p role="alert" className="field-error">
          {api.message}
        </p>
      )}
    </form>
  );
}

export default function LeadDetailPage() {
  const { id = "" } = useParams();
  const lead = useLead(id);
  const update = useUpdateLead(id);
  const canEdit = useCan("prospect:write");
  const [editing, setEditing] = useState(false);

  if (lead.isPending) return <Skeleton rows={6} />;
  if (lead.isError) return <ErrorState error={lead.error} onRetry={() => lead.refetch()} />;
  const p = lead.data;
  const stale = update.error instanceof ApiError && update.error.status === 412;

  const save = (v: LeadValues) =>
    update.mutate(
      {
        version: p.version,
        body: {
          company_name: v.company_name,
          website: blankToNull(v.website),
          industry: blankToNull(v.industry),
          region: blankToNull(v.region),
          problem_statement: blankToNull(v.problem_statement),
          consent_status: v.consent_status,
        },
      },
      { onSuccess: () => setEditing(false) },
    );

  return (
    <section>
      <p>
        <Link to="/leads">← Leads</Link>
      </p>
      <div className="page-head">
        <h1>{p.company_name}</h1>
        <StatusBadge status={p.status} />
      </div>
      {stale && (
        <div role="alert" className="error-box">
          Someone else changed this lead.{" "}
          <button
            type="button"
            onClick={() => {
              update.reset();
              void lead.refetch();
            }}
          >
            Reload latest
          </button>
        </div>
      )}
      {editing ? (
        <LeadForm
          defaults={{
            company_name: p.company_name,
            website: p.website ?? "",
            industry: p.industry ?? "",
            region: p.region ?? "",
            problem_statement: p.problem_statement ?? "",
            consent_status: p.consent_status,
          }}
          withContact={false}
          submitLabel="Save changes"
          pending={update.isPending}
          error={stale ? null : update.error}
          onSubmit={save}
        />
      ) : (
        <div className="card">
          <dl className="facts">
            <dt>Website</dt>
            <dd>{p.website ?? "—"}</dd>
            <dt>Industry</dt>
            <dd>{p.industry ?? "—"}</dd>
            <dt>Region</dt>
            <dd>{p.region ?? "—"}</dd>
            <dt>Source</dt>
            <dd>{p.lead_source === "chatbot" ? "Website chat" : "Manual entry"}</dd>
            <dt>Consent</dt>
            <dd>
              {p.consent_status}
              {p.consent_recorded_at && (
                <span className="muted small"> · {formatDate(p.consent_recorded_at)}</span>
              )}
            </dd>
            <dt>Problem statement</dt>
            <dd className="pre">{p.problem_statement ?? "—"}</dd>
          </dl>
          {canEdit && (
            <div className="actions">
              <button type="button" onClick={() => setEditing(true)}>
                Edit details
              </button>
              <label>
                <span className="sr-only">Change status</span>
                <select
                  aria-label="Change status"
                  value={MANUAL_STATUSES.includes(p.status) ? p.status : ""}
                  disabled={update.isPending}
                  onChange={(e) =>
                    update.mutate({
                      version: p.version,
                      body: { status: e.target.value as ProspectStatus },
                    })
                  }
                >
                  {!MANUAL_STATUSES.includes(p.status) && (
                    <option value="">{statusLabel(p.status)}</option>
                  )}
                  {MANUAL_STATUSES.map((s) => (
                    <option key={s} value={s}>
                      {statusLabel(s)}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          )}
        </div>
      )}
      <h2>Contacts</h2>
      {p.contacts.length === 0 ? (
        <p className="muted">No contacts yet.</p>
      ) : (
        <ul className="contacts">
          {p.contacts.map((c) => (
            <li key={c.id}>
              <strong>{c.name}</strong> {c.is_primary && <span className="badge">Primary</span>}
              <br />
              <span className="muted">
                {c.email}
                {c.title ? ` · ${c.title}` : ""}
              </span>
            </li>
          ))}
        </ul>
      )}
      {canEdit && <AddContact leadId={id} />}
    </section>
  );
}
