import { useReadiness } from "@/lib/queries";

import { PlaceholderPage } from "./placeholder";

export function SettingsPage() {
  return (
    <PlaceholderPage
      title="Settings"
      description="Search preferences, salary floors, exclusions, and per-source compliance decisions."
      emptyTitle="Nothing configured"
      emptyDescription="Set your role families, locations, excluded companies, and EGP/USD salary floors. The default mode is PREPARE_ONLY."
      useQuery={useReadiness}
    />
  );
}
