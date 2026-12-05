import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { Link, Navigate, useLocation } from "react-router";
import { z } from "zod";

import { ApiError } from "../../api/client";
import { Field } from "../../components/ui";
import { useLogin, useSession } from "./session";

const schema = z.object({
  email: z.string().trim().email("Enter a valid email"),
  password: z.string().min(1, "Enter your password"),
});
type Values = z.infer<typeof schema>;

export default function LoginPage() {
  const { data: me } = useSession();
  const login = useLogin();
  const location = useLocation();
  const { register, handleSubmit, formState } = useForm<Values>({ resolver: zodResolver(schema) });
  const from = (location.state as { from?: string } | null)?.from ?? "/";
  if (me) return <Navigate to={from} replace />;

  const error = login.error instanceof ApiError ? login.error : null;
  return (
    <div className="auth-page">
      <aside className="auth-story" aria-label="How proposals are built">
        <p className="auth-brand">
          <span className="brand-a">A</span>Insurtech <span>Proposal AI</span>
        </p>
        <h2>From a prospect's documents to an approved proposal.</h2>
        <ol className="auth-steps">
          {[
            ["Collect", "RFPs, requirement sheets and the prospect's website"],
            ["Analyse", "Requirements and capability fit, each with its source"],
            ["Estimate", "Effort, timeline and price from your approved rate card"],
            ["Propose", "A branded deck and PDF, revision by revision"],
            ["Approve and send", "A second person signs off the exact email and PDF"],
          ].map(([title, text]) => (
            <li key={title}>
              <strong>{title}</strong>
              <span>{text}</span>
            </li>
          ))}
        </ol>
      </aside>
      <form className="auth-card" onSubmit={handleSubmit((v) => login.mutate(v))} noValidate>
        <h1>Sign in</h1>
        <p className="muted">Use your workspace email and password.</p>
        <Field label="Email" error={formState.errors.email?.message}>
          <input type="email" autoComplete="username" {...register("email")} />
        </Field>
        <Field label="Password" error={formState.errors.password?.message}>
          <input type="password" autoComplete="current-password" {...register("password")} />
        </Field>
        <Link className="auth-forgot" to="/forgot-password">
          Forgot password?
        </Link>
        {error && (
          <p role="alert" className="field-error">
            {error.status === 429 ? "Too many attempts. Wait a few minutes." : error.message}
          </p>
        )}
        <button type="submit" className="primary" disabled={login.isPending}>
          {login.isPending ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
