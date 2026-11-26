import { useQuery } from "@tanstack/react-query";

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ErrorState, LoadingState } from "@/components/ui/page-states";
import { api } from "@/lib/api";

export function ResumeHistoryDialog({
  resumeId,
  label,
  open,
  onOpenChange,
}: {
  resumeId: string;
  label: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const history = useQuery({
    queryKey: ["resume-history", resumeId],
    queryFn: () => api.listResumeVersions(resumeId),
    enabled: open,
    staleTime: 0,
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Version history · {label}</DialogTitle>
          <DialogDescription>
            Stored documents and tailoring history. Choose a CV in an application to use
            it.
          </DialogDescription>
        </DialogHeader>
        {history.isPending ? <LoadingState label="Loading version history" /> : null}
        {history.error ? <ErrorState error={history.error} /> : null}
        <ul aria-label="Resume versions" className="max-h-96 overflow-y-auto space-y-3">
          {history.data?.map((item) => (
            <li key={`${item.entry_type}:${item.id}`} className="rounded border p-3">
              <p className="font-medium">{item.label}</p>
              <p className="text-sm text-secondary">
                {item.selectable ? "CV document" : "Tailoring record"} ·{" "}
                {item.artifact_available ? "File available" : "File unavailable"}
              </p>
              {item.created_at ? (
                <time dateTime={item.created_at} className="text-xs text-secondary">
                  {new Date(item.created_at).toLocaleString()}
                </time>
              ) : null}
            </li>
          ))}
        </ul>
      </DialogContent>
    </Dialog>
  );
}
