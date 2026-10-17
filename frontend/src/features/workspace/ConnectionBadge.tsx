import { Plug } from "@/components/ui/icons";

interface ConnectionBadgeProps {
  status: "connected" | "degraded" | "disconnected" | "unconfigured";
  onClick?: () => void;
}

export function ConnectionBadge({ status, onClick }: ConnectionBadgeProps) {
  const getBadgeDetails = () => {
    switch (status) {
      case "connected":
        return {
          label: "Providers Ready",
          dotColor: "bg-status-success",
          bgClass: "bg-status-success/10 text-status-success border-status-success/30",
        };
      case "degraded":
        return {
          label: "Providers Degraded",
          dotColor: "bg-status-action",
          bgClass: "bg-status-action/10 text-status-action border-status-action/30",
        };
      case "disconnected":
        return {
          label: "Offline / Disconnected",
          dotColor: "bg-status-danger",
          bgClass: "bg-status-danger/10 text-status-danger border-status-danger/30",
        };
      case "unconfigured":
      default:
        return {
          label: "Unconfigured",
          dotColor: "bg-muted-safe",
          bgClass: "bg-surface-sunken text-secondary border-border-subtle",
        };
    }
  };

  const details = getBadgeDetails();

  return (
    <button
      type="button"
      onClick={onClick}
      title="View connection & capability readiness"
      aria-label={`Connection status: ${details.label}`}
      className={[
        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium transition hover:brightness-95",
        details.bgClass,
      ].join(" ")}
    >
      <span className={["size-2 rounded-full", details.dotColor].join(" ")} />
      <Plug className="size-3" />
      <span>{details.label}</span>
    </button>
  );
}
