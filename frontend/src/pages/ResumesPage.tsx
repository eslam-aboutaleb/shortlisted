import { useReadiness } from "@/lib/queries";

import { PlaceholderPage } from "./placeholder";

export function ResumesPage() {
  return (
    <PlaceholderPage
      title="Resumes"
      description="Your original CV and the tailored versions generated per application."
      emptyTitle="No resumes"
      emptyDescription="Your original upload is immutable. Tailored versions reorder and emphasise existing facts; they never introduce new claims."
      useQuery={useReadiness}
    />
  );
}
