import { useQuery } from "@tanstack/react-query";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { api } from "@/lib/api";

export interface CapabilityItem {
  id: string;
  name: string;
  description: string;
  status: "available" | "unavailable" | "unsupported" | "unauthorized" | "broken";
  notes?: string;
}

export function CapabilitiesDialog({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const inventory = useQuery({
    queryKey: ["agent-capabilities"],
    queryFn: () => api.listAgentCapabilities(),
    enabled: open,
  });
  return (
    <Dialog
      open={open}
      onOpenChange={(value) => {
        if (!value) onClose();
      }}
    >
      <DialogContent>
        <DialogTitle>Agent capabilities</DialogTitle>
        <DialogDescription>
          Available operations and secure review steps for this account.
        </DialogDescription>
        {inventory.isPending ? <p role="status">Loading capabilities…</p> : null}
        {inventory.isError ? (
          <p role="alert">
            Capabilities could not be loaded.{" "}
            <button onClick={() => void inventory.refetch()}>Retry</button>
          </p>
        ) : null}
        <ul className="max-h-[60vh] space-y-3 overflow-y-auto">
          {inventory.data?.map((item) => (
            <li key={item.name} className="rounded-xl border border-border p-3 text-sm">
              <h3 className="font-semibold">{item.name.replaceAll("_", " ")}</h3>
              <p>{item.description}</p>
              <p className="text-secondary">{item.state.replaceAll("_", " ")}</p>
              {item.handoff ? (
                <a className="text-accent underline" href={item.handoff}>
                  Open review
                </a>
              ) : null}
            </li>
          ))}
        </ul>
      </DialogContent>
    </Dialog>
  );
}
