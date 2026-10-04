import { useReadiness } from "@/lib/queries";

import { PlaceholderPage } from "./placeholder";

export function DashboardPage() {
  return (
    <PlaceholderPage
      title="Dashboard"
      description="Discovery funnel, applications in flight, and anything waiting on you."
      emptyTitle="No runs yet"
      emptyDescription="Start a discovery run and the funnel, your shortlist, and every paused application will appear here."
      useQuery={useReadiness}
    />
  );
}
