import { useReadiness } from "@/lib/queries";

import { PlaceholderPage } from "./placeholder";

export function JobDetailsPage() {
  return (
    <PlaceholderPage
      title="Job Details"
      description="One job: its fit analysis, requirements, and the actions you can take."
      emptyTitle="No job selected"
      emptyDescription="Open a job from the Jobs page to see its full analysis, requirements, salary, and fit score."
      useQuery={useReadiness}
    />
  );
}
