import { zodResolver } from "@hookform/resolvers/zod";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { ApiError } from "../../api/client";
import { Empty, ErrorState, Field, Skeleton } from "../../components/ui";
import { type Requirement, useRequirements, useUpdateRequirement } from "./api";
import { CitationChips } from "./Evidence";

const STATUS_LABELS: Record<Requirement["user_status"], string> = {
  proposed: "Proposed",
  accepted: "Accepted",
  edited: "Edited",
  rejected: "Rejected",
};

const editSchema = z.object({
  description: z.string().trim().min(1, "Description is required").max(2000),
  category: z.string().trim().min(1, "Category is required").max(100),
  priority: z.enum(["must", "should", "could"]),
});
type EditValues = z.infer<typeof editSchema>;

function EditRequirement({
  req,
  pending,
  error,
  onSave,
  onCancel,
}: {
  req: Requirement;
  pending: boolean;
  error: ApiError | null;
  onSave: (v: EditValues) => void;
  onCancel: () => void;
}) {
  const { register, handleSubmit, formState } = useForm<EditValues>({
    resolver: zodResolver(editSchema),
    defaultValues: { description: req.description, category: req.category, priority: req.priority },
  });
  const server = error?.status === 422 ? error.fieldErrors : {};
  return (
    <form
      className="req-edit"
      noValidate
      aria-label={`Edit ${req.code}`}
      onSubmit={handleSubmit(onSave)}
    >
      <Field
        label="Description"
        error={formState.errors.description?.message ?? server.description}
      >
        <textarea rows={3} {...register("description")} />
      </Field>
      <div className="inline-form">
        <Field label="Category" error={formState.errors.category?.message ?? server.category}>
          <input {...register("category")} />
        </Field>
        <Field label="Priority" error={server.priority}>
          <select {...register("priority")}>
            <option value="must">Must</option>
            <option value="should">Should</option>
            <option value="could">Could</option>
          </select>
        </Field>
        <button type="submit" className="primary" disabled={pending || !formState.isDirty}>
          Save
        </button>
        <button type="button" onClick={onCancel} disabled={pending}>
          Cancel
        </button>
      </div>
    </form>
  );
}

export function RequirementsTable({
  prospectId,
  canEdit,
  enabled,
}: {
  prospectId: string;
  canEdit: boolean;
  enabled: boolean;
}) {
  const list = useRequirements(prospectId, enabled);
  const update = useUpdateRequirement(prospectId);
  const [editing, setEditing] = useState<string | null>(null);

  if (list.isPending) return <Skeleton rows={5} />;
  if (list.isError) return <ErrorState error={list.error} onRetry={() => list.refetch()} />;
  const rows = list.data.pages.flatMap((p) => p.items);
  if (rows.length === 0) return <Empty>No requirements were extracted.</Empty>;

  const apiError = update.error instanceof ApiError ? update.error : null;
  const stale = apiError?.status === 412;
  const busyId = update.isPending ? update.variables?.req.id : null;

  const setStatus = (req: Requirement, user_status: "accepted" | "rejected") =>
    update.mutate({ req, body: { user_status } });

  return (
    <>
      {stale && (
        <div role="alert" className="error-box">
          This requirement was changed by someone else. The latest version has been loaded; review
          it and try again.
        </div>
      )}
      {apiError && !stale && apiError.status !== 422 && (
        <p role="alert" className="field-error">
          {apiError.message}
        </p>
      )}
      <div className="table-scroll">
        <table className="table req-table" aria-busy={list.isFetching && !list.isFetchingNextPage}>
          <thead>
            <tr>
              <th scope="col">Code</th>
              <th scope="col">Description</th>
              <th scope="col">Category</th>
              <th scope="col">Priority</th>
              <th scope="col">Confidence</th>
              <th scope="col">Source</th>
              <th scope="col">Review</th>
              <th scope="col">Citations</th>
              {canEdit && <th scope="col">Actions</th>}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <th scope="row">{r.code}</th>
                <td>
                  {editing === r.id ? (
                    <EditRequirement
                      req={r}
                      pending={busyId === r.id}
                      error={update.variables?.req.id === r.id ? apiError : null}
                      onCancel={() => {
                        update.reset();
                        setEditing(null);
                      }}
                      onSave={(v) =>
                        update.mutate(
                          { req: r, body: { ...v, user_status: "edited" } },
                          { onSuccess: () => setEditing(null) },
                        )
                      }
                    />
                  ) : (
                    <>
                      {r.description}
                      {r.open_question && (
                        <span className="muted small block">Open question: {r.open_question}</span>
                      )}
                    </>
                  )}
                </td>
                <td>{r.category}</td>
                <td className="capitalize">{r.priority}</td>
                <td>{Math.round(r.confidence * 100)}%</td>
                <td>
                  <span className={`badge ${r.is_inferred ? "badge-inferred" : "badge-stated"}`}>
                    {r.is_inferred ? "Inferred" : "Stated"}
                  </span>
                </td>
                <td>
                  <span className={`badge badge-req-${r.user_status}`}>
                    {STATUS_LABELS[r.user_status]}
                  </span>
                </td>
                <td>
                  <CitationChips refs={r.evidence} />
                </td>
                {canEdit && (
                  <td>
                    <div className="row-actions">
                      <button
                        type="button"
                        aria-label={`Accept ${r.code}`}
                        disabled={busyId === r.id || r.user_status === "accepted"}
                        onClick={() => setStatus(r, "accepted")}
                      >
                        Accept
                      </button>
                      <button
                        type="button"
                        aria-label={`Reject ${r.code}`}
                        disabled={busyId === r.id || r.user_status === "rejected"}
                        onClick={() => setStatus(r, "rejected")}
                      >
                        Reject
                      </button>
                      <button
                        type="button"
                        aria-label={`Edit ${r.code}`}
                        disabled={busyId === r.id || editing === r.id}
                        onClick={() => {
                          update.reset();
                          setEditing(r.id);
                        }}
                      >
                        Edit
                      </button>
                    </div>
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {list.hasNextPage && (
        <button
          type="button"
          disabled={list.isFetchingNextPage}
          onClick={() => list.fetchNextPage()}
        >
          {list.isFetchingNextPage ? "Loading…" : "Load more"}
        </button>
      )}
    </>
  );
}
