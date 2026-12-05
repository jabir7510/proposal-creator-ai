import { useParams } from "react-router";

import { useCan } from "../auth/session";
import CrawlPanel from "./CrawlPanel";
import DocumentList from "./DocumentList";
import UploadPanel from "./UploadPanel";

/** Lead documents and website crawl (phases 2-3). Reviewers and approvers get read-only views. */
export default function DocumentsTab() {
  const { id = "" } = useParams();
  const canWrite = useCan("document:write");
  return (
    <section className="t1-documents">
      <h2>Documents and website</h2>
      {canWrite ? (
        <UploadPanel prospectId={id} />
      ) : (
        <p className="muted small" data-testid="read-only-note">
          Read-only: your role can view documents but not upload, delete or crawl.
        </p>
      )}
      <DocumentList prospectId={id} canWrite={canWrite} />
      <CrawlPanel prospectId={id} canWrite={canWrite} />
    </section>
  );
}
