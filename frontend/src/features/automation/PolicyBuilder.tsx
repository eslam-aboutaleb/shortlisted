import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  AUTO_APPLY_MODE_DESCRIPTIONS,
  AUTO_APPLY_MODE_LABELS,
  type AutoApplyMode,
  type AutomationPolicy,
  type AutomationPolicyCreate,
} from "./types";
import { useCreatePolicy, useAutomationCapabilities } from "./queries";

interface PolicyBuilderProps {
  initialPolicy?: AutomationPolicy | null;
  onSuccess?: () => void;
  onCancel?: () => void;
}

export function PolicyBuilder({
  initialPolicy,
  onSuccess,
  onCancel,
}: PolicyBuilderProps) {
  const createMutation = useCreatePolicy();
  const capabilities = useAutomationCapabilities();
  const available = (choice: AutoApplyMode) =>
    capabilities.data?.modes.some((item) => item.mode === choice && item.available) ??
    false;

  const [mode, setMode] = useState<AutoApplyMode>(initialPolicy?.mode ?? "REVIEW_EACH");
  const [rolesText, setRolesText] = useState(
    (initialPolicy?.roles ?? ["Software Engineer"]).join(", "),
  );
  const [locationsText, setLocationsText] = useState(
    (initialPolicy?.locations ?? ["Remote"]).join(", "),
  );
  const [minFitScore, setMinFitScore] = useState<number>(
    initialPolicy?.min_fit_score ?? 65,
  );
  const [maxAppsPerDay, setMaxAppsPerDay] = useState<number>(
    initialPolicy?.max_apps_per_day ?? 5,
  );
  const [schedule, setSchedule] = useState<string>(
    initialPolicy?.schedule ?? "0 9 * * 1-5",
  );
  const [isRecurringSubmit, setIsRecurringSubmit] = useState<boolean>(
    initialPolicy?.is_recurring_submit ?? false,
  );
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMsg(null);
    if (!available(mode)) {
      setErrorMsg("This mode is unavailable. Choose a supported review mode.");
      return;
    }

    const roles = rolesText
      .split(",")
      .map((r) => r.trim())
      .filter(Boolean);

    const locations = locationsText
      .split(",")
      .map((l) => l.trim())
      .filter(Boolean);

    if (mode === "AUTO_APPLY_ELIGIBLE" && !isRecurringSubmit) {
      setErrorMsg(
        "Explicit unattended submit confirmation is required for Auto-apply eligible mode.",
      );
      return;
    }

    const payload: AutomationPolicyCreate = {
      mode,
      roles,
      locations,
      min_fit_score: Number(minFitScore),
      max_apps_per_day: Number(maxAppsPerDay),
      max_apps_per_run: Math.min(Number(maxAppsPerDay) * 2, 20),
      schedule: schedule.trim() || null,
      is_recurring_submit: mode === "AUTO_APPLY_ELIGIBLE" && isRecurringSubmit,
    };

    createMutation.mutate(payload, {
      onSuccess: () => {
        onSuccess?.();
      },
      onError: (err: unknown) => {
        if (err instanceof Error) {
          setErrorMsg(err.message || "Failed to save policy.");
        } else {
          setErrorMsg("Failed to save policy.");
        }
      },
    });
  };

  return (
    <Card className="border shadow-sm">
      <form onSubmit={handleSubmit}>
        <CardHeader>
          <CardTitle>
            {initialPolicy ? "Update Automation Policy" : "Create Automation Policy"}
          </CardTitle>
          <CardDescription>
            Configure criteria and choose how much autonomy the assistant has over job
            discovery and applications.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-6">
          {errorMsg && (
            <div className="rounded-md bg-destructive/15 p-3 text-sm font-medium text-destructive">
              {errorMsg}
            </div>
          )}

          {/* Autonomy Mode */}
          <div className="space-y-3">
            <Label className="text-base font-semibold">Autonomy Mode</Label>
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              {(Object.keys(AUTO_APPLY_MODE_LABELS) as AutoApplyMode[]).map((m) => (
                <div
                  key={m}
                  onClick={() => {
                    if (!available(m)) return;
                    setMode(m);
                    if (m !== "AUTO_APPLY_ELIGIBLE") setIsRecurringSubmit(false);
                  }}
                  className={`cursor-pointer rounded-lg border p-4 transition-all ${
                    mode === m
                      ? "border-primary bg-primary/5 ring-1 ring-primary"
                      : "border-border hover:border-muted-foreground/30"
                  }`}
                >
                  <div className="flex items-center space-x-2">
                    <input
                      type="radio"
                      id={`mode-${m}`}
                      name="autonomyMode"
                      value={m}
                      checked={mode === m}
                      disabled={!available(m)}
                      onChange={() => setMode(m)}
                      className="text-primary focus:ring-primary"
                    />
                    <label
                      htmlFor={`mode-${m}`}
                      className="cursor-pointer font-medium text-foreground"
                    >
                      {AUTO_APPLY_MODE_LABELS[m]}
                    </label>
                  </div>
                  <p className="mt-2 text-xs text-muted-foreground">
                    {AUTO_APPLY_MODE_DESCRIPTIONS[m]}
                    {!available(m) ? (
                      <span className="block">
                        {capabilities.data?.modes.find((item) => item.mode === m)
                          ?.reason ?? "Capability status unavailable"}
                      </span>
                    ) : null}
                  </p>
                </div>
              ))}
            </div>
          </div>

          {/* Search Filters */}
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <div className="space-y-2">
              <Label htmlFor="roles">Target Roles (comma-separated)</Label>
              <Input
                id="roles"
                value={rolesText}
                onChange={(e) => setRolesText(e.target.value)}
                placeholder="Staff AI Engineer, Lead Backend"
                required
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="locations">Locations (comma-separated)</Label>
              <Input
                id="locations"
                value={locationsText}
                onChange={(e) => setLocationsText(e.target.value)}
                placeholder="Remote, London, Berlin"
                required
              />
            </div>
          </div>

          {/* Scoring & Budgets */}
          <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
            <div className="space-y-2">
              <Label htmlFor="minFit">Minimum Match Score (0–100)</Label>
              <Input
                id="minFit"
                type="number"
                min={0}
                max={100}
                step="any"
                value={minFitScore}
                onChange={(e) => setMinFitScore(Number(e.target.value))}
                required
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="maxDaily">Max Applications / Day</Label>
              <Input
                id="maxDaily"
                type="number"
                min={1}
                max={50}
                value={maxAppsPerDay}
                onChange={(e) => setMaxAppsPerDay(Number(e.target.value))}
                required
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="schedule">Schedule (Cron expression)</Label>
              <Input
                id="schedule"
                value={schedule}
                onChange={(e) => setSchedule(e.target.value)}
                placeholder="0 9 * * 1-5"
              />
              <p className="text-xs text-muted-foreground">
                Default: Mon-Fri at 9 AM UTC
              </p>
            </div>
          </div>

          {/* Explicit Safety Consent Warning for Auto-Apply */}
          {mode === "AUTO_APPLY_ELIGIBLE" && (
            <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-4">
              <h4 className="text-sm font-semibold text-amber-800 dark:text-amber-200">
                ⚠️ Explicit Consent Required for Unattended Auto-Apply
              </h4>
              <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">
                You are granting the agent permission to automatically submit applications
                on your behalf without manual review for each job, provided every
                deterministic policy gate passes.
              </p>
              <div className="mt-3 flex items-center space-x-2">
                <input
                  type="checkbox"
                  id="recurringConsent"
                  checked={isRecurringSubmit}
                  onChange={(e) => setIsRecurringSubmit(e.target.checked)}
                  className="rounded text-primary focus:ring-primary"
                />
                <label
                  htmlFor="recurringConsent"
                  className="cursor-pointer text-xs font-medium text-foreground"
                >
                  I explicitly authorize unattended recurring applications within these
                  exact boundaries.
                </label>
              </div>
            </div>
          )}
        </CardContent>
        <CardFooter className="flex justify-end space-x-3">
          {onCancel && (
            <Button type="button" variant="outline" onClick={onCancel}>
              Cancel
            </Button>
          )}
          <Button type="submit" disabled={createMutation.isPending || !available(mode)}>
            {createMutation.isPending
              ? "Saving..."
              : initialPolicy
                ? "Update Policy"
                : "Confirm Policy"}
          </Button>
        </CardFooter>
      </form>
    </Card>
  );
}
