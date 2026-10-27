import { useQuery } from "@tanstack/react-query";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { ControlLeaseBanner } from "@/features/applications/ControlLeaseBanner";
import { api } from "@/lib/api";
import type { DrawerTarget } from "./types";
import { ListingEvidencePanel } from "./ListingEvidencePanel";

export function WorkspaceDrawer({
  target,
  onClose,
}: {
  target: DrawerTarget;
  onClose: () => void;
}) {
  const detail = useQuery({
    queryKey: ["workspace-detail", target],
    enabled: Boolean(target && target.type !== "capabilities"),
    queryFn: async () =>
      target?.type === "job"
        ? await api.getJob(target.jobId)
        : target && (target.type === "application" || target.type === "browser")
          ? await api.getApplication(target.applicationId)
          : null,
  });
  return (
    <Dialog
      open={Boolean(target)}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent className="max-h-[90dvh] overflow-y-auto">
        <DialogTitle>
          {target?.type === "job" ? "Job details" : "Application details"}
        </DialogTitle>
        <DialogDescription>Saved observations for the selected record.</DialogDescription>
        {detail.isPending ? <p role="status">Loading details…</p> : null}
        {detail.isError ? (
          <p role="alert">
            Details unavailable.{" "}
            <button onClick={() => void detail.refetch()}>Retry</button>
          </p>
        ) : null}
        {target?.type === "browser" ? (
          <ControlLeaseBanner applicationId={target.applicationId} />
        ) : null}
        {detail.data ? (
          <>
            {target?.type === "job" && "description_text" in detail.data ? (
              <ListingEvidencePanel
                key={target.jobId}
                jobId={target.jobId}
                evidence={detail.data.listing_evidence}
                review={detail.data.search_review}
              />
            ) : null}
            <pre className="max-h-[65vh] overflow-auto whitespace-pre-wrap text-xs">
              {JSON.stringify(detail.data, null, 2)}
            </pre>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
