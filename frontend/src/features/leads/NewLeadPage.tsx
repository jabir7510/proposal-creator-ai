import { useNavigate } from "react-router";

import { useCreateLead } from "./api";
import { blankToNull, LeadForm, type LeadValues } from "./LeadForm";

export default function NewLeadPage() {
  const create = useCreateLead();
  const navigate = useNavigate();
  const submit = (v: LeadValues) =>
    create.mutate(
      {
        company_name: v.company_name,
        website: blankToNull(v.website),
        industry: blankToNull(v.industry),
        region: blankToNull(v.region),
        problem_statement: blankToNull(v.problem_statement),
        consent_status: v.consent_status,
        contacts:
          v.contact_name && v.contact_email
            ? [{ name: v.contact_name, email: v.contact_email, is_primary: true }]
            : [],
      },
      { onSuccess: (lead) => navigate(`/leads/${lead.id}`) },
    );
  return (
    <section>
      <h1>New lead</h1>
      <LeadForm
        defaults={{}}
        withContact
        submitLabel="Create lead"
        pending={create.isPending}
        error={create.error}
        onSubmit={submit}
      />
    </section>
  );
}
