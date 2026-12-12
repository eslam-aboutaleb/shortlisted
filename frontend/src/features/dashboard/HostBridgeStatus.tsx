import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

type HostEvent = {
  id: string;
  kind: string;
  state: string;
  path: string;
  summary: string | null;
  error: string | null;
};

export function HostBridgeStatus() {
  const [deliveryFailed, setDeliveryFailed] = useState(false);
  useEffect(() => {
    const failed = () => setDeliveryFailed(true);
    window.addEventListener("shortlisted-host-delivery-failed", failed);
    return () => window.removeEventListener("shortlisted-host-delivery-failed", failed);
  }, []);
  const status = useQuery({
    queryKey: ["host-bridge"],
    queryFn: () => api.hostBridge(),
    refetchInterval: 3000,
    retry: false,
  });
  if (deliveryFailed)
    return (
      <p role="alert" className="mb-4 rounded-md border border-border p-3 text-sm">
        Saved in Shortlisted, but Codex could not be notified. Check the connection before
        relying on host acknowledgement.
      </p>
    );
  if (!status.data?.enabled) return null;
  const events = status.data.events as HostEvent[];
  const pending = events.filter((event) =>
    ["pending", "running"].includes(event.state),
  ).length;
  const latest = events[0];
  return (
    <section
      aria-label="Codex connection"
      className="mb-4 rounded-md border border-border p-3 text-sm"
    >
      <p className="font-medium">Codex dashboard connection</p>
      <p role="status">
        {pending
          ? `${pending} dashboard update(s) waiting for Codex acknowledgement.`
          : latest?.state === "acknowledged"
            ? "Codex acknowledged your latest dashboard update."
            : latest?.state === "awaiting_result"
              ? "A dashboard update needs delivery reconciliation."
              : (latest?.error ??
                "Searches and saved configuration changes will be sent to Codex automatically.")}
      </p>
      {latest?.summary ? (
        <p className="mt-2 whitespace-pre-wrap">{latest.summary}</p>
      ) : null}
      <p className="mt-1 text-xs text-muted-foreground">
        Search execution and saved settings remain in Shortlisted.
      </p>
    </section>
  );
}
