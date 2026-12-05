import { zodResolver } from "@hookform/resolvers/zod";
import { useFieldArray, useForm } from "react-hook-form";
import { z } from "zod";

import { ApiError } from "../../api/client";
import { Field } from "../../components/ui";
import type { Claim, DraftEdit, ProposalDetail } from "./api";
import type { ClaimSection, ListSection } from "./citations";

const BASES = ["evidence", "assumption", "recommendation"] as const;

const claimsSchema = z.object({
  claims: z
    .array(
      z.object({
        text: z.string().trim().min(1, "Text is required").max(1500, "At most 1500 characters"),
        basis: z.enum(BASES),
        evidence: z.array(z.object({ evidence_id: z.string(), label: z.string() })),
      }),
    )
    .max(30, "At most 30 items"),
  change_summary: z.string().trim().max(500).optional(),
});
type ClaimValues = z.infer<typeof claimsSchema>;

const listSchema = z.object({
  text: z.string().max(30 * 601, "Too long"),
  change_summary: z.string().trim().max(500).optional(),
});
type ListValues = z.infer<typeof listSchema>;

interface SaveProps {
  pending: boolean;
  error: unknown;
  onSave: (body: DraftEdit) => void;
  onCancel: () => void;
}

/** Server-side 422 errors for this section (field paths like `executive_summary.0.text`). */
function sectionErrors(error: unknown, section: string): string[] {
  if (!(error instanceof ApiError) || error.status !== 422) return [];
  const fields = Object.entries(error.fieldErrors)
    .filter(([field]) => field === section || field.startsWith(`${section}.`))
    .map(([field, message]) => `${field}: ${message}`);
  return fields.length ? fields : [error.message];
}

function Footer({ pending, onCancel }: { pending: boolean; onCancel: () => void }) {
  return (
    <div className="actions">
      <button type="submit" className="primary" disabled={pending}>
        {pending ? "Saving…" : "Save as new revision"}
      </button>
      <button type="button" onClick={onCancel} disabled={pending}>
        Cancel
      </button>
    </div>
  );
}

function Errors({ messages }: { messages: string[] }) {
  if (!messages.length) return null;
  return (
    <div role="alert" className="error-box">
      {messages.map((m) => (
        <p key={m}>{m}</p>
      ))}
    </div>
  );
}

export function ClaimsEditor({
  section,
  label,
  claims,
  ...save
}: SaveProps & { section: ClaimSection; label: string; claims: Claim[] }) {
  const { register, control, handleSubmit, formState } = useForm<ClaimValues>({
    resolver: zodResolver(claimsSchema),
    defaultValues: {
      claims: claims.map((c) => ({ text: c.text, basis: c.basis, evidence: c.evidence ?? [] })),
    },
  });
  const { fields, append, remove } = useFieldArray({ control, name: "claims" });
  return (
    <form
      className="t4-editor"
      noValidate
      aria-label={`Edit ${label}`}
      onSubmit={handleSubmit((v) =>
        save.onSave({
          [section]: v.claims,
          change_summary: v.change_summary || undefined,
        } as DraftEdit),
      )}
    >
      {fields.map((field, i) => (
        <div key={field.id} className="t4-claim-edit">
          <Field
            label={`${label} item ${i + 1}`}
            error={formState.errors.claims?.[i]?.text?.message}
          >
            <textarea rows={3} {...register(`claims.${i}.text`)} />
          </Field>
          <Field label="Basis">
            <select {...register(`claims.${i}.basis`)}>
              {BASES.map((b) => (
                <option key={b} value={b}>
                  {b}
                </option>
              ))}
            </select>
          </Field>
          {field.evidence.length > 0 && (
            <p className="muted small">Sources kept: {field.evidence.length}</p>
          )}
          <button type="button" onClick={() => remove(i)}>
            Remove item
          </button>
        </div>
      ))}
      <button
        type="button"
        onClick={() => append({ text: "", basis: "recommendation", evidence: [] })}
      >
        Add item
      </button>
      <Field label="Change summary (optional)">
        <input {...register("change_summary")} />
      </Field>
      <Errors messages={sectionErrors(save.error, section)} />
      <Footer pending={save.pending} onCancel={save.onCancel} />
    </form>
  );
}

export function ListEditor({
  section,
  label,
  items,
  ...save
}: SaveProps & { section: ListSection; label: string; items: string[] }) {
  const { register, handleSubmit, formState } = useForm<ListValues>({
    resolver: zodResolver(listSchema),
    defaultValues: { text: items.join("\n") },
  });
  return (
    <form
      className="t4-editor"
      noValidate
      aria-label={`Edit ${label}`}
      onSubmit={handleSubmit((v) =>
        save.onSave({
          [section]: v.text
            .split("\n")
            .map((line) => line.trim())
            .filter(Boolean),
          change_summary: v.change_summary || undefined,
        } as DraftEdit),
      )}
    >
      <Field label={`${label} (one item per line)`} error={formState.errors.text?.message}>
        <textarea rows={Math.min(12, Math.max(4, items.length + 1))} {...register("text")} />
      </Field>
      <Field label="Change summary (optional)">
        <input {...register("change_summary")} />
      </Field>
      <Errors messages={sectionErrors(save.error, section)} />
      <Footer pending={save.pending} onCancel={save.onCancel} />
    </form>
  );
}

export function TitleEditor({ proposal, ...save }: SaveProps & { proposal: ProposalDetail }) {
  const schema = z.object({ title: z.string().trim().min(1, "Title is required").max(200) });
  const { register, handleSubmit, formState } = useForm<{ title: string }>({
    resolver: zodResolver(schema),
    defaultValues: { title: proposal.title },
  });
  return (
    <form
      className="t4-editor"
      noValidate
      aria-label="Edit title"
      onSubmit={handleSubmit((v) => save.onSave({ title: v.title } as DraftEdit))}
    >
      <Field label="Proposal title" error={formState.errors.title?.message}>
        <input {...register("title")} />
      </Field>
      <Errors messages={sectionErrors(save.error, "title")} />
      <Footer pending={save.pending} onCancel={save.onCancel} />
    </form>
  );
}
