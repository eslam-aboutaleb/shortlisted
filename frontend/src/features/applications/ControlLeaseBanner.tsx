import { useState, useEffect } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api, type ControlLease } from "@/lib/api";

interface ControlLeaseBannerProps {
  applicationId: string;
}

function UserCheckIcon() {
  return (
    <svg
      className="h-5 w-5"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
      <circle cx="9" cy="7" r="4" />
      <polyline points="16 11 18 13 22 9" />
    </svg>
  );
}

function BotIcon() {
  return (
    <svg
      className="h-5 w-5"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M12 8V4H8" />
      <rect width="16" height="12" x="4" y="8" rx="2" />
      <path d="M2 14h2M20 14h2M15 13v2M9 13v2" />
    </svg>
  );
}

function AlertTriangleIcon() {
  return (
    <svg
      className="h-5 w-5"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z" />
      <line x1="12" y1="9" x2="12" y2="13" />
      <line x1="12" y1="17" x2="12.01" y2="17" />
    </svg>
  );
}

function ShieldCheckIcon() {
  return (
    <svg
      className="h-3.5 w-3.5"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z" />
      <path d="m9 12 2 2 4-4" />
    </svg>
  );
}

function ArrowRightLeftIcon() {
  return (
    <svg
      className="h-3.5 w-3.5"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <polyline points="8 17 3 12 8 7" />
      <line x1="3" y1="12" x2="21" y2="12" />
      <polyline points="16 7 21 12 16 17" />
    </svg>
  );
}

export function ControlLeaseBanner({ applicationId }: ControlLeaseBannerProps) {
  const [lease, setLease] = useState<ControlLease | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    let mounted = true;
    api
      .getBrowserLease(applicationId)
      .then((l) => {
        if (mounted) setLease(l);
      })
      .catch(
        (err) =>
          mounted &&
          setError(
            err instanceof Error ? err.message : "Browser control could not be loaded.",
          ),
      );
    return () => {
      mounted = false;
    };
  }, [applicationId, retry]);

  async function handleTakeover() {
    setError(null);
    setLoading(true);
    try {
      const updated = await api.takeoverBrowserLease(applicationId, {
        reason: "User manual takeover requested from browser view",
      });
      setLease(updated);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Browser takeover failed. Refresh the control state before continuing.",
      );
    } finally {
      setLoading(false);
    }
  }

  async function handleHandback() {
    setError(null);
    setLoading(true);
    try {
      const updated = await api.handbackBrowserLease(applicationId, {
        verified: true,
        notes: "Candidate released control back to autonomous agent",
      });
      setLease(updated);
    } catch (err) {
      setError(
        err instanceof Error
          ? err.message
          : "Browser handback failed. You still hold control.",
      );
    } finally {
      setLoading(false);
    }
  }

  if (!lease)
    return error ? (
      <p role="alert" className="text-sm text-status-danger">
        {error}{" "}
        <button
          type="button"
          onClick={() => {
            setError(null);
            setRetry((value) => value + 1);
          }}
        >
          Refresh browser control
        </button>
      </p>
    ) : null;

  const isUser = lease.state === "USER_TAKEOVER";
  const isIntervention = lease.state === "INTERVENTION_REQUIRED";

  return (
    <div
      className={`rounded-lg border p-4 shadow-sm transition-colors ${
        isUser
          ? "border-amber-500/30 bg-amber-500/10 dark:bg-amber-950/20"
          : isIntervention
            ? "border-destructive/30 bg-destructive/10"
            : "border-border-subtle bg-card"
      }`}
      role="region"
      aria-label="Browser Control Lease"
    >
      {error ? (
        <p role="alert" className="mb-2 text-sm text-status-danger">
          {error}
        </p>
      ) : null}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div className="flex items-center gap-3">
          <div
            className={`rounded-full p-2 ${
              isUser
                ? "bg-amber-500/20 text-amber-600 dark:text-amber-400"
                : isIntervention
                  ? "bg-destructive/20 text-destructive"
                  : "bg-primary/10 text-primary"
            }`}
          >
            {isUser ? (
              <UserCheckIcon />
            ) : isIntervention ? (
              <AlertTriangleIcon />
            ) : (
              <BotIcon />
            )}
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="font-semibold text-sm">
                Control Lease:{" "}
                {isUser
                  ? "Candidate (Manual)"
                  : isIntervention
                    ? "Intervention Needed"
                    : "Agent Exclusive"}
              </span>
              <Badge
                variant={
                  isUser ? "default" : isIntervention ? "destructive" : "secondary"
                }
                className="text-[10px] uppercase font-mono"
              >
                {lease.state}
              </Badge>
            </div>
            <p className="text-xs text-muted-foreground mt-0.5">
              {isUser
                ? "You hold the control lease. When finished with your actions, hand control back to the agent."
                : isIntervention
                  ? `Agent paused for intervention (${lease.intervention_type}): ${lease.intervention_reason || "Action required"}`
                  : "Agent is driving the browser session autonomously. You can take over at any time."}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2 self-end sm:self-auto">
          {lease.checkpoint_verification_status === "VERIFIED" && (
            <span className="hidden md:flex items-center gap-1 text-xs text-emerald-600 dark:text-emerald-400 font-medium">
              <ShieldCheckIcon />
              Checkpoint Verified
            </span>
          )}

          {isUser ? (
            <Button
              size="sm"
              variant="default"
              disabled={loading}
              onClick={handleHandback}
              className="gap-1.5 text-xs"
            >
              <ArrowRightLeftIcon />
              Hand Back to Agent
            </Button>
          ) : (
            <Button
              size="sm"
              variant="outline"
              disabled={loading}
              onClick={handleTakeover}
              className="gap-1.5 text-xs"
            >
              <UserCheckIcon />
              Take Over Control
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
