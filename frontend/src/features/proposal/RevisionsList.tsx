import { ErrorState, Skeleton, formatDate } from "../../components/ui";
import { useRevisions } from "./api";

export function RevisionsList({
  proposalId,
  selected,
  onSelect,
}: {
  proposalId: string;
  selected: number;
  onSelect: (revision: number) => void;
}) {
  const revisions = useRevisions(proposalId);
  if (revisions.isPending) return <Skeleton rows={2} />;
  if (revisions.isError)
    return <ErrorState error={revisions.error} onRetry={() => void revisions.refetch()} />;
  return (
    <section className="card" aria-label="Revisions">
      <h3>Revisions</h3>
      <table className="table">
        <thead>
          <tr>
            <th scope="col">Revision</th>
            <th scope="col">Created</th>
            <th scope="col">Change</th>
            <th scope="col">Hash</th>
            <th scope="col">
              <span className="sr-only">Show slides</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {revisions.data.items.map((r) => (
            <tr key={r.id} aria-current={r.number === selected ? "true" : undefined}>
              <td>{r.number}</td>
              <td>{formatDate(r.created_at)}</td>
              <td>{r.change_summary ?? "—"}</td>
              <td>
                <code>{r.content_hash.slice(0, 12)}</code>
              </td>
              <td>
                <button
                  type="button"
                  disabled={r.number === selected}
                  onClick={() => onSelect(r.number)}
                >
                  {r.number === selected ? "Showing" : `Show slides r${r.number}`}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
