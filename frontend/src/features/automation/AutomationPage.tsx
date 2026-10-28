import { useState } from "react";
import { PageHeader } from "@/components/layout/AppShell";
import { LoadingState } from "@/components/ui/page-states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { BatchView } from "./BatchView";
import { PolicyBuilder } from "./PolicyBuilder";
import {
  useAutomationPolicy,
  usePausePolicy,
  useRevokePolicy,
  useAutomationCapabilities,
} from "./queries";
import { AUTO_APPLY_MODE_LABELS } from "./types";

export function AutomationPage() {
  const { data: policy, isLoading } = useAutomationPolicy();
  const capabilities = useAutomationCapabilities();
  const policyAvailable =
    capabilities.data?.modes.some(
      (mode) => mode.mode === policy?.mode && mode.available,
    ) ?? false;
  const pauseMutation = usePausePolicy();
  const revokeMutation = useRevokePolicy();
  const [isEditing, setIsEditing] = useState(false);

  const hasPolicy = Boolean(policy && policy.is_active);

  return (
    <div className="container mx-auto space-y-8 py-6">
      <PageHeader
        title="Automation Control Center"
        description="Manage scheduled discovery and preparation. Review each application before submission."
      />

      {/* Safety Notice Banner */}
      <div className="rounded-lg border border-border bg-card p-4 text-xs text-muted-foreground shadow-sm">
        Automated employer submission is unavailable. Supported batch runs prepare
        applications for your review.
      </div>

      {/* Active Policy or Empty State */}
      {isLoading ? (
        <LoadingState label="Loading active automation policy" />
      ) : isEditing || !policy || !policy.is_active ? (
        <PolicyBuilder
          initialPolicy={hasPolicy && policy ? policy : null}
          onSuccess={() => setIsEditing(false)}
          onCancel={hasPolicy ? () => setIsEditing(false) : undefined}
        />
      ) : (
        <Card className="border shadow-sm">
          <CardHeader>
            <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
              <div>
                <div className="flex items-center space-x-3">
                  <CardTitle className="text-xl">
                    Active Search & Automation Policy
                  </CardTitle>
                  <Badge variant="outline">Version {policy.policy_version}</Badge>
                  {policy.allows_auto_submit &&
                  capabilities.data?.supports_unattended_submission &&
                  policyAvailable ? (
                    <Badge variant="default" className="bg-amber-600">
                      Unattended Auto-Apply Active
                    </Badge>
                  ) : (
                    <Badge variant="secondary">
                      {policyAvailable
                        ? `Supervised (${AUTO_APPLY_MODE_LABELS[policy.mode]})`
                        : "Unavailable — no automated submission"}
                    </Badge>
                  )}
                </div>
                <CardDescription className="mt-1">
                  Confirmed on {new Date(policy.confirmed_at).toLocaleDateString()}
                </CardDescription>
              </div>

              <div className="flex items-center space-x-2">
                <Button size="sm" variant="outline" onClick={() => setIsEditing(true)}>
                  Edit Policy
                </Button>
                {policy.schedule && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => pauseMutation.mutate()}
                    disabled={pauseMutation.isPending}
                  >
                    Pause Schedule
                  </Button>
                )}
                <Button
                  size="sm"
                  variant="ghost"
                  className="text-destructive hover:bg-destructive/10"
                  onClick={() => revokeMutation.mutate()}
                  disabled={revokeMutation.isPending}
                >
                  Revoke Policy
                </Button>
              </div>
            </div>
          </CardHeader>

          <CardContent className="space-y-4">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <div className="rounded-md border p-3">
                <span className="text-xs text-muted-foreground">Target Roles</span>
                <p className="mt-1 font-medium text-foreground">
                  {policy.roles.length > 0 ? policy.roles.join(", ") : "Any role"}
                </p>
              </div>
              <div className="rounded-md border p-3">
                <span className="text-xs text-muted-foreground">Locations</span>
                <p className="mt-1 font-medium text-foreground">
                  {policy.locations.length > 0
                    ? policy.locations.join(", ")
                    : "Any location"}
                </p>
              </div>
              <div className="rounded-md border p-3">
                <span className="text-xs text-muted-foreground">Minimum Fit Score</span>
                <p className="mt-1 font-medium text-foreground">
                  {policy.min_fit_score} / 100
                </p>
              </div>
              <div className="rounded-md border p-3">
                <span className="text-xs text-muted-foreground">Schedule / Budget</span>
                <p className="mt-1 font-medium text-foreground">
                  {policy.schedule ? `${policy.schedule}` : "Manual only"} • Max{" "}
                  {policy.max_apps_per_day}/day
                </p>
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      {/* Batch History Section */}
      <BatchView />
    </div>
  );
}
