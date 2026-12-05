import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { ApiError } from "../../api/client";
import { Field } from "../../components/ui";
import type { EmailDraftIn } from "./api";

// Line breaks in a header would let someone inject extra headers (for example Bcc).
const noLineBreaks = (v: string) => !/[\r\n\u0085\u2028\u2029]/.test(v);

export const draftSchema = z.object({
  recipient_email: z
    .string()
    .trim()
    .min(1, "Recipient is required")
    .max(320)
    .email("Enter one valid email address")
    .refine(noLineBreaks, "Line breaks are not allowed"),
  subject: z
    .string()
    .trim()
    .min(1, "Subject is required")
    .max(200, "Keep the subject under 200 characters")
    .refine(noLineBreaks, "Line breaks are not allowed"),
  body: z.string().trim().min(1, "Message is required").max(20_000),
});
export type DraftValues = z.infer<typeof draftSchema>;

export function EmailDraftForm({
  defaults,
  saved,
  pending,
  error,
  onSubmit,
}: {
  defaults: DraftValues;
  /** The defaults are already stored: saving needs a change. */
  saved: boolean;
  pending: boolean;
  error: unknown;
  onSubmit: (values: EmailDraftIn) => void;
}) {
  const { register, handleSubmit, formState } = useForm<DraftValues>({
    resolver: zodResolver(draftSchema),
    defaultValues: defaults,
  });
  const api = error instanceof ApiError ? error : null;
  const server = api?.fieldErrors ?? {};
  const err = (name: keyof DraftValues) => formState.errors[name]?.message ?? server[name];

  return (
    <form
      className="form-grid"
      aria-label="Email draft"
      onSubmit={handleSubmit(onSubmit)}
      noValidate
    >
      <Field label="Recipient" error={err("recipient_email")}>
        <input type="email" autoComplete="off" {...register("recipient_email")} />
      </Field>
      <Field label="Subject" error={err("subject")}>
        <input {...register("subject")} />
      </Field>
      <div className="wide">
        <Field label="Message" error={err("body")}>
          <textarea rows={7} {...register("body")} />
        </Field>
      </div>
      {api && api.status !== 422 && (
        <p role="alert" className="field-error wide">
          {api.message}
          {api.requestId && <span className="muted small"> (ref {api.requestId})</span>}
        </p>
      )}
      <div className="wide">
        <button type="submit" disabled={pending || (saved && !formState.isDirty)}>
          {pending ? "Saving…" : "Save email draft"}
        </button>
      </div>
    </form>
  );
}
