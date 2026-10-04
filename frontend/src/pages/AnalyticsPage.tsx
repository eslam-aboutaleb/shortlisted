import { useReadiness } from "@/lib/queries";

import { PlaceholderPage } from "./placeholder";

export function AnalyticsPage() {
  return (
    <PlaceholderPage
      title="Analytics"
      description="Discovery and application funnels, source quality, and time-to-hire."
      emptyTitle="No analytics yet"
      emptyDescription="Run discovery and apply to jobs; the funnel, source quality, and cycle-time charts appear here."
      useQuery={useReadiness}
    />
  );
}
