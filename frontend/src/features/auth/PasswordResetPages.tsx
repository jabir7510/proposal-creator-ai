import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useForm } from "react-hook-form";
import { Link, useLocation } from "react-router";
import { z } from "zod";

import { ApiError, apiRequest } from "../../api/client";
import type { components } from "../../api/schema";
import { Field } from "../../components/ui";

type Accepted = components["schemas"]["AcceptedOut"];

function AuthShell({ children }: { children: ReactNode }) {
  return (
    <div className="auth-page auth-page-single">
      <div className="auth-card">
        <p className="auth-brand-dark">
          <span className="brand-a">A</span>Insurtech <span>Proposal AI</span>
        </p>
        {children}
      </div>
    </div>
  );
}

function errorText(error: unknown): string | null {
  if (!error) return null;
  if (error instanceof ApiError) {
    return error.status === 429 ? "Too many attempts. Wait a few minutes." : error.message;
  }
  return "Something went wrong. Check your connection and try again.";
}

const requestSchema = z.object({ email: z.string().trim().email("Enter a valid email") });

/** Step 1: ask for a reset link. The answer never reveals whether the account exists. */
export function ForgotPasswordPage() {
  const send = useMutation({
    mutationFn: (body: z.infer<typeof requestSchema>) =>
      apiRequest<Accepted>("/auth/password-reset", { method: "POST", json: body, noRefresh: true }),
  });
  const { register, handleSubmit, formState } = useForm<z.infer<typeof requestSchema>>({
    resolver: zodResolver(requestSchema),
  });
  if (send.isSuccess) {
    return (
      <AuthShell>
        <h1>Check your email</h1>
        <p role="status">{send.data.message}</p>
        <p className="muted">The link expires in 30 minutes and works once.</p>
        <Link to="/login">Back to sign in</Link>
      </AuthShell>
    );
  }
  const error = errorText(send.error);
  return (
    <AuthShell>
      <form onSubmit={handleSubmit((v) => send.mutate(v))} noValidate className="auth-form">
        <h1>Reset your password</h1>
        <p className="muted">Enter your workspace email and we will send you a reset link.</p>
        <Field label="Email" error={formState.errors.email?.message}>
          <input type="email" autoComplete="username" {...register("email")} />
        </Field>
        {error && (
          <p role="alert" className="field-error">
            {error}
          </p>
        )}
        <button type="submit" className="primary" disabled={send.isPending}>
          {send.isPending ? "Sending…" : "Send reset link"}
        </button>
        <Link to="/login">Back to sign in</Link>
      </form>
    </AuthShell>
  );
}

const resetSchema = z
  .object({
    password: z.string().min(12, "Use at least 12 characters").max(256),
    confirm: z.string(),
  })
  .refine((v) => v.password === v.confirm, {
    path: ["confirm"],
    message: "The passwords do not match",
  });

/** Step 2: the emailed link opens this page; the token is in the URL fragment. */
export function ResetPasswordPage() {
  const { hash } = useLocation();
  const token = new URLSearchParams(hash.replace(/^#/, "")).get("token") ?? "";
  const reset = useMutation({
    mutationFn: (password: string) =>
      apiRequest<Accepted>("/auth/password-reset/confirm", {
        method: "POST",
        json: { token, password },
        noRefresh: true,
      }),
  });
  const { register, handleSubmit, formState } = useForm<z.infer<typeof resetSchema>>({
    resolver: zodResolver(resetSchema),
  });

  if (!token) {
    return (
      <AuthShell>
        <h1>Link incomplete</h1>
        <p>Open the link from the email exactly as it was sent, or request a new one.</p>
        <Link to="/forgot-password">Request a new link</Link>
      </AuthShell>
    );
  }
  if (reset.isSuccess) {
    return (
      <AuthShell>
        <h1>Password changed</h1>
        <p role="status">{reset.data.message}</p>
        <Link className="button primary" to="/login">
          Sign in
        </Link>
      </AuthShell>
    );
  }
  const error = errorText(reset.error);
  return (
    <AuthShell>
      <form
        onSubmit={handleSubmit((v) => reset.mutate(v.password))}
        noValidate
        className="auth-form"
      >
        <h1>Choose a new password</h1>
        <p className="muted">At least 12 characters. You will be signed out everywhere else.</p>
        <Field label="New password" error={formState.errors.password?.message}>
          <input type="password" autoComplete="new-password" {...register("password")} />
        </Field>
        <Field label="Repeat new password" error={formState.errors.confirm?.message}>
          <input type="password" autoComplete="new-password" {...register("confirm")} />
        </Field>
        {error && (
          <p role="alert" className="field-error">
            {error}{" "}
            {reset.error instanceof ApiError && reset.error.status === 400 && (
              <Link to="/forgot-password">Request a new link</Link>
            )}
          </p>
        )}
        <button type="submit" className="primary" disabled={reset.isPending}>
          {reset.isPending ? "Saving…" : "Save new password"}
        </button>
      </form>
    </AuthShell>
  );
}
