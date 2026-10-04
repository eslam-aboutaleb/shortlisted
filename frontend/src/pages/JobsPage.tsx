import { useReadiness } from "@/lib/queries";

import { PlaceholderPage } from "./placeholder";

export function JobsPage() {
  return (
    <PlaceholderPage
      title="Jobs"
      description="Discovered jobs, their fit analysis, and your shortlist."
      emptyTitle="No jobs discovered"
      emptyDescription="Configure your search matrix on the Settings page, then run discovery. Salary-unknown postings are kept and labelled, never hidden."
      useQuery={useReadiness}
    />
  );
}
