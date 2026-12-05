import { useQueryClient } from "@tanstack/react-query";

import { ApiError } from "../../api/client";
import { Empty, ErrorState, Skeleton, formatDate } from "../../components/ui";
import { isTerminal, useJobProgress } from "../../hooks/useJobProgress";
import { useLead } from "../leads/api";
import { documentKeys, useCrawlJobs, useCrawlPages, useStartCrawl } from "./api";

const PAGE_STATUS: Record<string, string> = {
  fetched: "Extracted",
  unchanged: "Unchanged",
  skipped: "Skipped",
  blocked: "Blocked",
  failed: "Failed",
};

function CrawlPages({ prospectId, jobId }: { prospectId: string; jobId: string }) {
  const pages = useCrawlPages(prospectId, jobId);
  if (pages.isPending) return <Skeleton rows={3} />;
  if (pages.isError) return <ErrorState error={pages.error} onRetry={() => pages.refetch()} />;
  const items = pages.data.pages.flatMap((p) => p.items);
  if (items.length === 0)
    return <p className="muted small">No pages were recorded for this crawl.</p>;
  return (
    <>
      <table className="table" aria-label="Crawled pages" aria-busy={pages.isFetching}>
        <thead>
          <tr>
            <th>Page</th>
            <th>Status</th>
            <th>HTTP</th>
            <th>Title</th>
          </tr>
        </thead>
        <tbody>
          {items.map((p) => (
            <tr key={p.id} data-testid="crawl-page-row">
              <td className="t1-url">{p.final_url ?? p.url}</td>
              <td>
                <span className={`badge t1-page-${p.status}`}>
                  {PAGE_STATUS[p.status] ?? p.status}
                </span>
                {p.error_code && (
                  <span className="muted small"> {p.error_code.replaceAll("_", " ")}</span>
                )}
              </td>
              <td>{p.http_status ?? "—"}</td>
              <td>{p.title ?? ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {pages.hasNextPage && (
        <button
          type="button"
          disabled={pages.isFetchingNextPage}
          onClick={() => pages.fetchNextPage()}
        >
          Load more pages
        </button>
      )}
    </>
  );
}

export default function CrawlPanel({
  prospectId,
  canWrite,
}: {
  prospectId: string;
  canWrite: boolean;
}) {
  const client = useQueryClient();
  const lead = useLead(prospectId);
  const crawls = useCrawlJobs(prospectId);
  const start = useStartCrawl(prospectId);
  const latest = crawls.data?.[0] ?? null;
  const job = useJobProgress(latest?.id, () => {
    void client.invalidateQueries({
      queryKey: documentKeys.crawlPages(prospectId, latest?.id ?? null),
    });
    void client.invalidateQueries({ queryKey: documentKeys.crawlJobs(prospectId) });
  });
  const current = job.data ?? latest ?? undefined;
  const running = !!current && !isTerminal(current);
  const website = lead.data?.website;

  return (
    <div className="card t1-crawl">
      <div className="page-head">
        <h3>Website</h3>
        {canWrite && (
          <button
            type="button"
            className="primary"
            disabled={!website || running || start.isPending}
            onClick={() => start.mutate()}
          >
            {start.isPending ? "Starting…" : running ? "Crawling…" : "Crawl website"}
          </button>
        )}
      </div>
      {website ? (
        <p className="muted small">
          Crawls up to the configured page and depth limits on <strong>{website}</strong>, honouring
          robots.txt. Private and internal addresses are always blocked.
        </p>
      ) : (
        <p className="muted small">Add a website to this lead to crawl it.</p>
      )}
      {start.error instanceof ApiError && (
        <p role="alert" className="field-error">
          {start.error.message}
        </p>
      )}
      {crawls.isPending ? (
        <Skeleton rows={2} />
      ) : crawls.isError ? (
        <ErrorState error={crawls.error} onRetry={() => crawls.refetch()} />
      ) : !current ? (
        <Empty>No crawl yet.</Empty>
      ) : (
        <>
          <div className="t1-crawl-status" aria-live="polite" data-testid="crawl-status">
            <strong>Last crawl:</strong> {current.status}
            {current.current_stage && running && <> · {current.current_stage}</>}
            <span className="muted small"> · started {formatDate(current.created_at)}</span>
            {running && (
              <span
                className="progress t1-progress"
                role="progressbar"
                aria-label="Crawl progress"
                aria-valuenow={current.progress_percent}
                aria-valuemin={0}
                aria-valuemax={100}
              >
                <span style={{ width: `${current.progress_percent}%` }} />
              </span>
            )}
            {current.status === "failed" && (
              <p role="alert" className="field-error">
                {current.safe_error_message ?? "The crawl failed."}
              </p>
            )}
          </div>
          <CrawlPages prospectId={prospectId} jobId={current.id} />
        </>
      )}
    </div>
  );
}
