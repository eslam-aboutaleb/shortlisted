import { useReadiness } from "@/lib/queries";

import { PlaceholderPage } from "./placeholder";

export function ApplicationReviewPage() {
  return (
    <PlaceholderPage
      title="Application Review"
      description="Every answer with its origin and evidence, the readiness checklist, and submission."
      emptyTitle="Nothing to review"
      emptyDescription="Prepare an application and it lands here for review. Nothing is submitted without your explicit approval."
      useQuery={useReadiness}
    />
  );
}
