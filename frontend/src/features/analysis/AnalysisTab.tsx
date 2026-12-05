import { useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router";

import { ApiError } from "../../api/client";
import { Empty, ErrorState, Skeleton, formatDate } from "../../components/ui";
import { isTerminal, useJobProgress } from "../../hooks/useJobProgress";
import { useCan } from "../auth/session";
import {
  type AnalysisLatest,
  type Claim,
  type EvidenceRef,
  type Fit,
  type Profile,
  type ProfileClaim,
  analysisKeys,
  useAnalysisLatest,
  useRunAnalysis,
} from "./api";
import { CitationChips, EvidenceProvider } from "./Evidence";
import { RequirementsTable } from "./RequirementsTable";

const BASIS_LABELS: Record<Claim["basis"], string> = {
  evidence: "Evidence",
  recommendation: "Recommendation",
  assumption: "Assumption",
};

const MATCH_LABELS: Record<Fit["match_type"], string> = {
  existing_product: "Existing product",
  configurable_extension: "Configurable extension",
  custom_development: "Custom development",
  consulting_service: "Consulting service",
  third_party_dependency: "Third-party dependency",
  not_currently_supported: "Not currently supported",
};

const STAGE_LABELS: Record<string, string> = {
  queued: "Waiting to start",
};

type Labels = Map<string, string>;

function refsFor(ids: string[] | undefined, labels: Labels): EvidenceRef[] {
  return [...new Set(ids ?? [])].map((id) => ({
    evidence_id: id,
    label: labels.get(id) ?? "Source",
  }));
}

/** Evidence labels known from the summary, so profile and fit chips get readable names. */
function evidenceLabels(latest: AnalysisLatest): Labels {
  const labels: Labels = new Map();
  const s = latest.summary;
  if (!s) return labels;
  for (const r of s.references) labels.set(r.evidence_id, r.label);
  for (const list of [
    s.executive_summary,
    s.understanding,
    s.pain_points,
    s.objectives,
    s.solution_overview,
  ]) {
    for (const c of list) for (const r of c.evidence) labels.set(r.evidence_id, r.label);
  }
  return labels;
}

function ClaimList({ claims }: { claims: Claim[] }) {
  if (claims.length === 0) return <p className="muted">None identified.</p>;
  return (
    <ul className="claims">
      {claims.map((c, i) => (
        <li key={i}>
          <span className={`badge badge-basis-${c.basis}`}>{BASIS_LABELS[c.basis]}</span> {c.text}{" "}
          <CitationChips refs={c.evidence} />
        </li>
      ))}
    </ul>
  );
}

function ProfileClaims({ claims, labels }: { claims?: ProfileClaim[]; labels: Labels }) {
  if (!claims?.length) return <p className="muted">None identified.</p>;
  return (
    <ul className="claims">
      {claims.map((c, i) => (
        <li key={i}>
          {c.text} <CitationChips refs={refsFor(c.evidence_ids, labels)} />
        </li>
      ))}
    </ul>
  );
}

function Bullets({ items, empty = "None listed." }: { items: string[]; empty?: string }) {
  if (items.length === 0) return <p className="muted">{empty}</p>;
  return (
    <ul>
      {items.map((t, i) => (
        <li key={i}>{t}</li>
      ))}
    </ul>
  );
}

function ProfileSection({ profile, labels }: { profile: Profile; labels: Labels }) {
  return (
    <section aria-labelledby="profile-h" className="analysis-section">
      <h2 id="profile-h">Prospect profile</h2>
      <div className="card">
        <h3>Company summary</h3>
        <ProfileClaims claims={profile.company_summary} labels={labels} />
        <h3>Profile fields</h3>
        {profile.fields?.length ? (
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Field</th>
                <th scope="col">Value</th>
                <th scope="col">Basis</th>
                <th scope="col">Confidence</th>
                <th scope="col">Citations</th>
              </tr>
            </thead>
            <tbody>
              {profile.fields.map((f, i) => (
                <tr key={i}>
                  <td className="capitalize">{f.name.replaceAll("_", " ")}</td>
                  <td>{f.value}</td>
                  <td>
                    <span className={`badge badge-${f.basis === "fact" ? "fact" : "inference"}`}>
                      {f.basis === "fact" ? "Fact" : "Inference"}
                    </span>
                  </td>
                  <td>{Math.round(f.confidence * 100)}%</td>
                  <td>
                    <CitationChips refs={refsFor(f.evidence_ids, labels)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="muted">No profile fields.</p>
        )}
        <div className="two-col">
          <div>
            <h3>Pain points</h3>
            <ProfileClaims claims={profile.pain_points} labels={labels} />
          </div>
          <div>
            <h3>Objectives</h3>
            <ProfileClaims claims={profile.objectives} labels={labels} />
          </div>
        </div>
      </div>
    </section>
  );
}

function FitMatrix({ fit, labels }: { fit: Fit[]; labels: Labels }) {
  return (
    <section aria-labelledby="fit-h" className="analysis-section">
      <h2 id="fit-h">Capability fit matrix</h2>
      {fit.length === 0 ? (
        <Empty>No capability fit was produced.</Empty>
      ) : (
        <div className="table-scroll">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Requirement</th>
                <th scope="col">Capability</th>
                <th scope="col">Match type</th>
                <th scope="col">Confidence</th>
                <th scope="col">Notes</th>
                <th scope="col">Citations</th>
              </tr>
            </thead>
            <tbody>
              {fit.map((f) => (
                <tr key={f.id}>
                  <th scope="row">{f.requirement_code}</th>
                  <td>{f.capability_name ?? <em>Requires confirmation</em>}</td>
                  <td>{MATCH_LABELS[f.match_type] ?? f.match_type}</td>
                  <td className="capitalize">{f.confidence}</td>
                  <td>
                    {f.needs_confirmation && (
                      <span className="badge badge-confirm">Needs confirmation</span>
                    )}{" "}
                    {f.explanation}
                    {f.gaps && <span className="muted small block">Gaps: {f.gaps}</span>}
                  </td>
                  <td>
                    <CitationChips refs={refsFor(f.evidence_ids, labels)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function SolutionDesign({ summary }: { summary: NonNullable<AnalysisLatest["summary"]> }) {
  const lists: [string, string[]][] = [
    ["Architecture components", summary.architecture_components],
    ["Integrations", summary.integrations],
    ["In scope", summary.in_scope],
    ["Out of scope", summary.out_of_scope],
    ["Deliverables", summary.deliverables],
    ["Risks", summary.risks],
    ["Dependencies", summary.dependencies],
    ["Success metrics", summary.success_metrics],
  ];
  return (
    <>
      <section aria-labelledby="solution-h" className="analysis-section">
        <h2 id="solution-h">Solution design</h2>
        <div className="card">
          <h3>Executive summary</h3>
          <ClaimList claims={summary.executive_summary} />
          <h3>Our understanding</h3>
          <ClaimList claims={summary.understanding} />
          <h3>Solution overview</h3>
          <ClaimList claims={summary.solution_overview} />
          <div className="design-grid">
            {lists.map(([title, items]) => (
              <div key={title}>
                <h3>{title}</h3>
                <Bullets items={items} />
              </div>
            ))}
          </div>
        </div>
      </section>
      <section aria-labelledby="assumptions-h" className="analysis-section callout">
        <h2 id="assumptions-h">Assumptions</h2>
        <p className="muted small">Not confirmed by the prospect; validate during discovery.</p>
        <Bullets items={summary.assumptions} empty="No assumptions recorded." />
      </section>
      <section aria-labelledby="questions-h" className="analysis-section callout">
        <h2 id="questions-h">Open questions</h2>
        <Bullets items={summary.open_questions} empty="No open questions." />
      </section>
    </>
  );
}

function RunPanel({ prospectId, latest }: { prospectId: string; latest: AnalysisLatest | null }) {
  const client = useQueryClient();
  const canRun = useCan("analysis:run");
  const run = useRunAnalysis(prospectId);
  const persisted = latest?.run;
  const resumeId =
    persisted && (persisted.status === "queued" || persisted.status === "running")
      ? persisted.job_id
      : null;
  const jobId = run.data?.job_id ?? resumeId;
  const job = useJobProgress(jobId, () =>
    client.invalidateQueries({ queryKey: analysisKeys.all(prospectId) }),
  );
  const active = !!jobId && !isTerminal(job.data);
  const runError = run.error instanceof ApiError ? run.error : null;
  const failedJob = job.data?.status === "failed" ? job.data : null;

  return (
    <div className="card run-panel">
      <div className="page-head">
        <div>
          <h2 className="flush">Analysis</h2>
          {persisted && (
            <p className="muted small">
              Last run {formatDate(persisted.created_at)} · {persisted.provider} · {persisted.model}
            </p>
          )}
        </div>
        {canRun && (
          <button
            type="button"
            className="primary"
            disabled={run.isPending || active}
            onClick={() => {
              run.reset();
              run.mutate(undefined, {
                onError: (e) => {
                  if (e instanceof ApiError && e.code === "analysis_in_progress") {
                    void client.invalidateQueries({ queryKey: analysisKeys.latest(prospectId) });
                  }
                },
              });
            }}
          >
            {active ? "Analysis running…" : persisted ? "Run analysis again" : "Run analysis"}
          </button>
        )}
      </div>
      {active && (
        <div className="job-progress" aria-live="polite">
          <div
            className="progress"
            role="progressbar"
            aria-label="Analysis progress"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={job.data?.progress_percent ?? 0}
          >
            <span style={{ width: `${job.data?.progress_percent ?? 0}%` }} />
          </div>
          <p className="small">
            {job.data
              ? `${STAGE_LABELS[job.data.current_stage ?? job.data.status] ?? job.data.current_stage ?? job.data.status} · ${job.data.progress_percent}%`
              : "Starting…"}
          </p>
        </div>
      )}
      {runError && (
        <p role="alert" className="field-error">
          {runError.code === "analysis_in_progress"
            ? "An analysis is already running for this lead; its progress is shown above."
            : runError.message}
          {runError.requestId && (
            <span className="muted small"> (Reference: {runError.requestId})</span>
          )}
        </p>
      )}
      {(failedJob || persisted?.status === "failed") && !active && (
        <div role="alert" className="error-box">
          <p>
            The last analysis run failed
            {(failedJob?.safe_error_code ?? persisted?.safe_error_code) &&
              ` (${failedJob?.safe_error_code ?? persisted?.safe_error_code})`}
            .
          </p>
          {failedJob?.safe_error_message && <p>{failedJob.safe_error_message}</p>}
        </div>
      )}
    </div>
  );
}

function Results({ prospectId, latest }: { prospectId: string; latest: AnalysisLatest }) {
  const canEdit = useCan("analysis:run");
  const labels = evidenceLabels(latest);
  const profile = latest.profile as Profile | null;
  const previous = latest.result_run_id && latest.result_run_id !== latest.run.id;
  return (
    <EvidenceProvider>
      {latest.run.is_fake && (
        <div className="warning-box" role="note">
          Results from the offline fake AI provider prove pipeline behaviour, not model quality.
        </div>
      )}
      {previous && <p className="muted">Showing results from the most recent successful run.</p>}
      {profile && <ProfileSection profile={profile} labels={labels} />}
      <section aria-labelledby="req-h" className="analysis-section">
        <h2 id="req-h">Requirements register</h2>
        <RequirementsTable prospectId={prospectId} canEdit={canEdit} enabled />
      </section>
      <FitMatrix fit={latest.fit} labels={labels} />
      {latest.summary && <SolutionDesign summary={latest.summary} />}
    </EvidenceProvider>
  );
}

export default function AnalysisTab() {
  const { id = "" } = useParams();
  const latest = useAnalysisLatest(id);
  if (latest.isPending) return <Skeleton rows={6} />;
  if (latest.isError) return <ErrorState error={latest.error} onRetry={() => latest.refetch()} />;
  const data = latest.data;
  const hasResults = !!data?.result_run_id;
  return (
    <section className="analysis">
      <RunPanel prospectId={id} latest={data} />
      {hasResults && data ? (
        <Results prospectId={id} latest={data} />
      ) : (
        <Empty>
          {data
            ? "No results yet. They appear here when the run completes."
            : "This lead has not been analysed yet. Index its documents, then run the analysis."}
        </Empty>
      )}
    </section>
  );
}
