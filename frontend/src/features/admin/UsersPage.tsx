import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { ApiError, apiRequest } from "../../api/client";
import type { Member, Role } from "../../api/types";
import { ErrorState, Field, Skeleton } from "../../components/ui";
import { useSession } from "../auth/session";

const ROLES: { value: Role; label: string }[] = [
  { value: "super_admin", label: "Super Admin" },
  { value: "staff", label: "Staff" },
];
const key = ["admin", "users"] as const;
const schema = z.object({
  email: z.string().trim().email("Enter a valid email"),
  full_name: z.string().trim().min(1, "Name is required").max(200),
  role: z.enum(["super_admin", "staff"]),
  password: z.string().min(12, "At least 12 characters"),
});

export default function UsersPage() {
  const client = useQueryClient();
  const { data: me } = useSession();
  const members = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => apiRequest<Member[]>("/admin/users", { signal }),
  });
  const invalidate = () => client.invalidateQueries({ queryKey: key });
  const add = useMutation({
    mutationFn: (body: z.infer<typeof schema>) =>
      apiRequest<Member>("/admin/users", { method: "POST", json: body }),
    onSuccess: () => {
      reset();
      void invalidate();
    },
  });
  const changeRole = useMutation({
    mutationFn: ({ id, role }: { id: string; role: Role }) =>
      apiRequest<void>(`/admin/users/${id}`, { method: "PATCH", json: { role } }),
    onSettled: invalidate,
  });
  const { register, handleSubmit, formState, reset } = useForm<z.infer<typeof schema>>({
    resolver: zodResolver(schema),
    defaultValues: { role: "staff" },
  });
  if (members.isPending) return <Skeleton />;
  if (members.isError) return <ErrorState error={members.error} />;
  const addError = add.error instanceof ApiError ? add.error : null;
  const roleError = changeRole.error instanceof ApiError ? changeRole.error : null;

  return (
    <section>
      <h1>Users</h1>
      {roleError && (
        <p role="alert" className="field-error">
          {roleError.message}
        </p>
      )}
      <table className="table">
        <thead>
          <tr>
            <th>Name</th>
            <th>Email</th>
            <th>Role</th>
          </tr>
        </thead>
        <tbody>
          {members.data.map((m) => (
            <tr key={m.user_id}>
              <td>{m.full_name}</td>
              <td>{m.email}</td>
              <td>
                <select
                  aria-label={`Role for ${m.full_name}`}
                  value={m.role}
                  disabled={changeRole.isPending || m.user_id === me?.user.id}
                  onChange={(e) =>
                    changeRole.mutate({ id: m.user_id, role: e.target.value as Role })
                  }
                >
                  {ROLES.map((r) => (
                    <option key={r.value} value={r.value}>
                      {r.label}
                    </option>
                  ))}
                </select>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <h2>Add user</h2>
      <form className="card form-grid" noValidate onSubmit={handleSubmit((v) => add.mutate(v))}>
        <Field label="Email" error={formState.errors.email?.message ?? addError?.fieldErrors.email}>
          <input type="email" {...register("email")} />
        </Field>
        <Field label="Full name" error={formState.errors.full_name?.message}>
          <input {...register("full_name")} />
        </Field>
        <Field label="Role">
          <select {...register("role")}>
            {ROLES.map((r) => (
              <option key={r.value} value={r.value}>
                {r.label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Initial password" error={formState.errors.password?.message}>
          <input type="password" autoComplete="new-password" {...register("password")} />
        </Field>
        {addError && addError.status !== 422 && (
          <p role="alert" className="field-error wide">
            {addError.message}
          </p>
        )}
        <div className="wide">
          <button type="submit" className="primary" disabled={add.isPending}>
            Add user
          </button>
        </div>
      </form>
    </section>
  );
}
