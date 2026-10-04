import { useReadiness } from "@/lib/queries";

import { PlaceholderPage } from "./placeholder";

export function ApplicationsPage() {
  return (
    <PlaceholderPage
      title="Applications"
      description="Every application, its status, and the answers awaiting your review."
      emptyTitle="No applications"
      emptyDescription="Applications are prepared to READY_FOR_REVIEW first. Nothing is ever submitted without you clicking Submit."
      useQuery={useReadiness}
    />
  );
}
