import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { ApiError, apiRequest } from "../../api/client";
import type { Member, Permission, RoleCreate, RoleDefinition, RoleUpdate } from "../../api/types";
import { ErrorState, Field, Skeleton } from "../../components/ui";
import { useSession } from "../auth/session";

const SUPER_ADMIN_VALUE = "super_admin";
const usersKey = ["admin", "users"] as const;
const rolesKey = ["admin", "roles"] as const;

const PERMISSION_GROUPS: { group: string; items: { value: Permission; label: string }[] }[] = [
  {
    group: "Leads & Documents",
    items: [
      { value: "prospect:read", label: "View leads" },
      { value: "prospect:write", label: "Create & edit leads" },
      { value: "document:write", label: "Upload documents & crawl" },
    ],
  },
  {
    group: "Analysis & Estimates",
    items: [
      { value: "analysis:run", label: "Run AI analysis" },
      { value: "estimate:edit", label: "Draft & edit estimates" },
    ],
  },
  {
    group: "Proposals & Approval",
    items: [
      { value: "proposal:read", label: "View proposals" },
      { value: "proposal:edit", label: "Create & edit proposals" },
      { value: "proposal:submit", label: "Submit for approval" },
      { value: "proposal:approve", label: "Approve or reject proposals" },
      { value: "proposal:send", label: "Send proposal emails" },
    ],
  },
  {
    group: "Catalogue & Administration",
    items: [
      { value: "catalog:read", label: "View capabilities" },
      { value: "catalog:manage", label: "Manage capabilities" },
      { value: "rate_card:manage", label: "Manage rate cards" },
      { value: "user:manage", label: "Manage users & roles" },
      { value: "audit:read", label: "View audit log" },
      { value: "metrics:read", label: "View admin metrics" },
    ],
  },
];

const ALL_PERMISSIONS: Permission[] = PERMISSION_GROUPS.flatMap((g) => g.items.map((i) => i.value));

const userSchema = z.object({
  email: z.string().trim().email("Enter a valid email"),
  full_name: z.string().trim().min(1, "Name is required").max(200),
  role_selection: z.string().min(1, "Select a role"),
  password: z.string().min(12, "At least 12 characters"),
});

function toAssignment(selection: string): {
  is_super_admin: boolean;
  custom_role_id: string | null;
} {
  return selection === SUPER_ADMIN_VALUE
    ? { is_super_admin: true, custom_role_id: null }
    : { is_super_admin: false, custom_role_id: selection };
}

function memberRoleValue(m: Member): string {
  return m.is_super_admin ? SUPER_ADMIN_VALUE : (m.custom_role_id ?? "");
}

export default function UsersPage() {
  const client = useQueryClient();
  const { data: me } = useSession();
  const members = useQuery({
    queryKey: usersKey,
    queryFn: ({ signal }) => apiRequest<Member[]>("/admin/users", { signal }),
  });
  const roles = useQuery({
    queryKey: rolesKey,
    queryFn: ({ signal }) => apiRequest<RoleDefinition[]>("/admin/roles", { signal }),
  });

  const invalidateAll = () => {
    void client.invalidateQueries({ queryKey: usersKey });
    void client.invalidateQueries({ queryKey: rolesKey });
  };

  const addUser = useMutation({
    mutationFn: (body: z.infer<typeof userSchema>) =>
      apiRequest<Member>("/admin/users", {
        method: "POST",
        json: {
          email: body.email,
          full_name: body.full_name,
          password: body.password,
          ...toAssignment(body.role_selection),
        },
      }),
    onSuccess: () => {
      resetUser();
      invalidateAll();
    },
  });

  const changeRole = useMutation({
    mutationFn: ({ id, selection }: { id: string; selection: string }) =>
      apiRequest<void>(`/admin/users/${id}`, {
        method: "PATCH",
        json: toAssignment(selection),
      }),
    onSettled: invalidateAll,
  });

  const {
    register: registerUser,
    handleSubmit: handleUserSubmit,
    formState: userFormState,
    reset: resetUser,
  } = useForm<z.infer<typeof userSchema>>({
    resolver: zodResolver(userSchema),
    defaultValues: { role_selection: SUPER_ADMIN_VALUE },
  });

  if (members.isPending || roles.isPending) return <Skeleton />;
  if (members.isError) return <ErrorState error={members.error} />;
  if (roles.isError) return <ErrorState error={roles.error} />;

  const addError = addUser.error instanceof ApiError ? addUser.error : null;
  const roleChangeError = changeRole.error instanceof ApiError ? changeRole.error : null;
  const customRoles = roles.data;

  return (
    <section>
      <h1>Users &amp; roles</h1>

      <RolesSection roles={customRoles} onChanged={invalidateAll} />

      <h2>Users</h2>
      {roleChangeError && (
        <p role="alert" className="field-error">
          {roleChangeError.message}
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
                  value={memberRoleValue(m)}
                  disabled={changeRole.isPending || m.user_id === me?.user.id}
                  onChange={(e) => changeRole.mutate({ id: m.user_id, selection: e.target.value })}
                >
                  <option value={SUPER_ADMIN_VALUE}>Super Admin</option>
                  {customRoles.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.name}
                    </option>
                  ))}
                </select>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <h3>Add user</h3>
      <form
        className="card form-grid"
        noValidate
        onSubmit={handleUserSubmit((v) => addUser.mutate(v))}
      >
        <Field
          label="Email"
          error={userFormState.errors.email?.message ?? addError?.fieldErrors.email}
        >
          <input type="email" {...registerUser("email")} />
        </Field>
        <Field label="Full name" error={userFormState.errors.full_name?.message}>
          <input {...registerUser("full_name")} />
        </Field>
        <Field label="Role" error={userFormState.errors.role_selection?.message}>
          <select {...registerUser("role_selection")}>
            <option value={SUPER_ADMIN_VALUE}>Super Admin</option>
            {customRoles.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Initial password" error={userFormState.errors.password?.message}>
          <input type="password" autoComplete="new-password" {...registerUser("password")} />
        </Field>
        {addError && addError.status !== 422 && (
          <p role="alert" className="field-error wide">
            {addError.message}
          </p>
        )}
        <div className="wide">
          <button type="submit" className="primary" disabled={addUser.isPending}>
            Add user
          </button>
        </div>
      </form>
    </section>
  );
}

function RolesSection({ roles, onChanged }: { roles: RoleDefinition[]; onChanged: () => void }) {
  const [editing, setEditing] = useState<RoleDefinition | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [selected, setSelected] = useState<Set<Permission>>(() => new Set());
  const [nameError, setNameError] = useState<string | null>(null);

  const startEdit = (role: RoleDefinition) => {
    setEditing(role);
    setName(role.name);
    setDescription(role.description);
    setSelected(new Set(role.permissions));
    setNameError(null);
  };

  const resetForm = () => {
    setEditing(null);
    setName("");
    setDescription("");
    setSelected(new Set());
    setNameError(null);
  };

  const saveRole = useMutation({
    mutationFn: (payload: { id?: string; body: RoleCreate | RoleUpdate }) =>
      payload.id
        ? apiRequest<RoleDefinition>(`/admin/roles/${payload.id}`, {
            method: "PATCH",
            json: payload.body,
          })
        : apiRequest<RoleDefinition>("/admin/roles", { method: "POST", json: payload.body }),
    onSuccess: () => {
      resetForm();
      onChanged();
    },
  });

  const deleteRole = useMutation({
    mutationFn: (id: string) => apiRequest<void>(`/admin/roles/${id}`, { method: "DELETE" }),
    onSuccess: onChanged,
  });

  const togglePermission = (perm: Permission) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(perm)) next.delete(perm);
      else next.add(perm);
      return next;
    });
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) {
      setNameError("Role name is required");
      return;
    }
    setNameError(null);
    saveRole.mutate({
      id: editing?.id,
      body: {
        name: trimmed,
        description: description.trim(),
        permissions: [...selected],
      },
    });
  };

  const saveError = saveRole.error instanceof ApiError ? saveRole.error : null;
  const deleteError = deleteRole.error instanceof ApiError ? deleteRole.error : null;

  return (
    <div className="roles-section">
      <h2>Roles</h2>
      {deleteError && (
        <p role="alert" className="field-error">
          {deleteError.message}
        </p>
      )}
      <table className="table">
        <thead>
          <tr>
            <th>Role</th>
            <th>Description</th>
            <th>Permissions</th>
            <th>Users</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>
              <strong>Super Admin</strong>
            </td>
            <td className="muted">Full access to every operation in this workspace.</td>
            <td>All permissions (built-in)</td>
            <td>—</td>
            <td className="muted small">Built-in</td>
          </tr>
          {roles.map((r) => (
            <tr key={r.id}>
              <td>
                <strong>{r.name}</strong>
              </td>
              <td className="muted">{r.description || "—"}</td>
              <td>{r.permissions.length} selected</td>
              <td>{r.member_count}</td>
              <td>
                <div className="actions">
                  <button type="button" onClick={() => startEdit(r)}>
                    Edit
                  </button>
                  <button
                    type="button"
                    disabled={deleteRole.isPending || r.member_count > 0}
                    title={
                      r.member_count > 0 ? "Reassign users before deleting this role" : undefined
                    }
                    onClick={() => deleteRole.mutate(r.id)}
                  >
                    Delete
                  </button>
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <h3>{editing ? `Edit role: ${editing.name}` : "Create custom role"}</h3>
      <form className="card form-grid" noValidate onSubmit={handleSubmit}>
        <Field label="Role name" error={nameError ?? saveError?.fieldErrors.name}>
          <input
            value={name}
            maxLength={80}
            placeholder="e.g. Sales, Approver, Analyst"
            onChange={(e) => setName(e.target.value)}
          />
        </Field>
        <Field label="Description (optional)">
          <input
            value={description}
            maxLength={300}
            placeholder="What this role can do"
            onChange={(e) => setDescription(e.target.value)}
          />
        </Field>
        <div className="wide">
          <div className="perm-header">
            <span className="field-label">Permissions ({selected.size} selected)</span>
            <span className="actions">
              <button
                type="button"
                className="link"
                onClick={() => setSelected(new Set(ALL_PERMISSIONS))}
              >
                Select all
              </button>
              <button type="button" className="link" onClick={() => setSelected(new Set())}>
                Clear
              </button>
            </span>
          </div>
          <div className="perm-groups">
            {PERMISSION_GROUPS.map((group) => (
              <fieldset key={group.group} className="perm-group">
                <legend>{group.group}</legend>
                {group.items.map((item) => (
                  <label key={item.value} className="perm-check">
                    <input
                      type="checkbox"
                      checked={selected.has(item.value)}
                      onChange={() => togglePermission(item.value)}
                    />
                    <span>{item.label}</span>
                  </label>
                ))}
              </fieldset>
            ))}
          </div>
        </div>
        {saveError && saveError.status !== 422 && (
          <p role="alert" className="field-error wide">
            {saveError.message}
          </p>
        )}
        <div className="wide actions">
          <button type="submit" className="primary" disabled={saveRole.isPending}>
            {editing ? "Save role" : "Create role"}
          </button>
          {editing && (
            <button type="button" onClick={resetForm}>
              Cancel
            </button>
          )}
        </div>
      </form>
    </div>
  );
}
