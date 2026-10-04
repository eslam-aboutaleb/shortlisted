import { useReadiness } from "@/lib/queries";

import { PlaceholderPage } from "./placeholder";

export function ProfilePage() {
  return (
    <PlaceholderPage
      title="Profile"
      description="The extracted profile and the career facts behind it."
      emptyTitle="No profile yet"
      emptyDescription="Upload your CV to extract a profile. Every extracted fact keeps a link to the passage it came from."
      useQuery={useReadiness}
    />
  );
}
