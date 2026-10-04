import { useReadiness } from "@/lib/queries";

import { PlaceholderPage } from "./placeholder";

export function AnswerBankPage() {
  return (
    <PlaceholderPage
      title="Answer Bank"
      description="Reusable answers to the questions ATS forms keep asking."
      emptyTitle="No saved answers"
      emptyDescription="Answers you confirm once can be reused. EEO answers default to “prefer not to answer” and are never inferred."
      useQuery={useReadiness}
    />
  );
}
