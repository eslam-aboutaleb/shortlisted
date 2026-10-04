import { useReadiness } from "@/lib/queries";

import { PlaceholderPage } from "./placeholder";

export function ApplicationBrowserPage() {
  return (
    <PlaceholderPage
      title="Browser Automation"
      description="The live ATS session: the form the agent is filling, and every interrupt that needs you."
      emptyTitle="No browser session"
      emptyDescription="The browser view drives the ATS application form. It is desktop-focused; on a smaller screen it shows this message instead of a broken layout."
      useQuery={useReadiness}
    />
  );
}
