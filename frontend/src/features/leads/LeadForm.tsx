import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { ApiError } from "../../api/client";
import { Field } from "../../components/ui";

const optional = z.string().trim().max(120).optional();
export const leadSchema = z.object({
  company_name: z.string().trim().min(1, "Company name is required").max(200),
  website: z.string().trim().max(2048).optional(),
  industry: optional,
  region: optional,
  problem_statement: z.string().trim().max(5000).optional(),
  consent_status: z.enum(["unknown", "granted", "denied"]),
  contact_name: z.string().trim().max(200).optional(),
  contact_email: z
    .union([z.literal(""), z.string().trim().email("Enter a valid email")])
    .optional(),
});
export type LeadValues = z.infer<typeof leadSchema>;

const FIELD_MAP: Record<string, keyof LeadValues> = {
  "contacts.0.email": "contact_email",
  "contacts.0.name": "contact_name",
};

export function LeadForm({
  defaults,
  withContact,
  submitLabel,
  pending,
  error,
  onSubmit,
}: {
  defaults: Partial<LeadValues>;
  withContact: boolean;
  submitLabel: string;
  pending: boolean;
  error: unknown;
  onSubmit: (values: LeadValues) => void;
}) {
  const { register, handleSubmit, formState } = useForm<LeadValues>({
    resolver: zodResolver(leadSchema),
    defaultValues: { consent_status: "unknown", ...defaults },
  });
  const api = error instanceof ApiError ? error : null;
  const serverErrors: Partial<Record<keyof LeadValues, string>> = {};
  for (const [field, message] of Object.entries(api?.fieldErrors ?? {})) {
    serverErrors[FIELD_MAP[field] ?? (field as keyof LeadValues)] = message;
  }
  const err = (name: keyof LeadValues) => formState.errors[name]?.message ?? serverErrors[name];

  return (
    <form className="card form-grid" onSubmit={handleSubmit(onSubmit)} noValidate>
      <Field label="Company name" error={err("company_name")}>
        <input {...register("company_name")} />
      </Field>
      <Field label="Website" error={err("website")} hint="Only this domain will be crawled.">
        <input placeholder="example.com" {...register("website")} />
      </Field>
      <Field label="Industry" error={err("industry")}>
        <input {...register("industry")} />
      </Field>
      <Field label="Region" error={err("region")}>
        <input {...register("region")} />
      </Field>
      <Field label="Problem statement" error={err("problem_statement")}>
        <textarea rows={4} {...register("problem_statement")} />
      </Field>
      <Field label="Consent to store and contact" error={err("consent_status")}>
        <select {...register("consent_status")}>
          <option value="unknown">Not recorded</option>
          <option value="granted">Granted</option>
          <option value="denied">Denied</option>
        </select>
      </Field>
      {withContact && (
        <>
          <Field label="Contact name" error={err("contact_name")}>
            <input {...register("contact_name")} />
          </Field>
          <Field label="Contact email" error={err("contact_email")}>
            <input type="email" {...register("contact_email")} />
          </Field>
        </>
      )}
      {api && api.status !== 422 && (
        <p role="alert" className="field-error wide">
          {api.status === 412
            ? "Someone else changed this lead. Reload to see their changes."
            : api.message}
          {api.requestId && <span className="muted small"> (ref {api.requestId})</span>}
        </p>
      )}
      <div className="wide">
        <button type="submit" className="primary" disabled={pending}>
          {pending ? "Saving…" : submitLabel}
        </button>
      </div>
    </form>
  );
}

export function blankToNull(value: string | undefined): string | null {
  return value && value.trim() ? value.trim() : null;
}
