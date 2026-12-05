import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { Navigate, useLocation } from "react-router";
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
      <form className="card auth-card" onSubmit={handleSubmit((v) => login.mutate(v))} noValidate>
        <h1>
          <span className="brand-a">A</span>Insurtech Proposal AI
        </h1>
        <p className="muted">Demonstration system — sign in with a demo account.</p>
        <Field label="Email" error={formState.errors.email?.message}>
          <input type="email" autoComplete="username" {...register("email")} />
        </Field>
        <Field label="Password" error={formState.errors.password?.message}>
          <input type="password" autoComplete="current-password" {...register("password")} />
        </Field>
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
