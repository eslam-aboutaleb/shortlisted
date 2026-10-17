import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { LoadingState } from "@/components/ui/page-states";
import { BATCH_STATUS_LABELS } from "./types";
import { useBatchRuns, useCancelBatch, usePauseBatch, useResumeBatch } from "./queries";

export function BatchView() {
  const { data, isLoading } = useBatchRuns();
  const pauseMutation = usePauseBatch();
  const cancelMutation = useCancelBatch();
  const resumeMutation = useResumeBatch();

  const batches = data?.items ?? [];

  if (isLoading) {
    return <LoadingState label="Loading batch history" />;
  }

  if (batches.length === 0) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>Batch Executions</CardTitle>
          <CardDescription>Multi-job batch runs will appear here.</CardDescription>
        </CardHeader>
        <CardContent>
          <p className="text-sm text-muted-foreground">
            No batch runs have been started yet.
          </p>
        </CardContent>
      </Card>
    );
  }

  const getStatusVariant = (status: string) => {
    switch (status) {
      case "COMPLETED":
        return "secondary";
      case "RUNNING":
        return "default";
      case "CANCELLED":
      case "FAILED":
        return "destructive";
      default:
        return "outline";
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle>Batch Executions</CardTitle>
        <CardDescription>
          Recent durable multi-job runs with isolated per-job progress.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <div className="divide-y divide-border">
          {batches.map((batch) => (
            <div key={batch.id} className="py-4 first:pt-0 last:pb-0">
              <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
                <div>
                  <div className="flex items-center space-x-2">
                    <span className="font-mono text-sm font-semibold text-foreground">
                      Batch {batch.id.slice(0, 8)}
                    </span>
                    <Badge variant={getStatusVariant(batch.status)}>
                      {BATCH_STATUS_LABELS[batch.status] ?? batch.status}
                    </Badge>
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
                    <span>Mode: {batch.mode}</span>
                    <span>•</span>
                    <span>Total: {batch.total}</span>
                    <span>•</span>
                    <span className="text-emerald-600 dark:text-emerald-400">
                      Succeeded: {batch.succeeded}
                    </span>
                    {batch.failed > 0 && (
                      <>
                        <span>•</span>
                        <span className="text-rose-600 dark:text-rose-400">
                          Failed: {batch.failed}
                        </span>
                      </>
                    )}
                    {batch.skipped > 0 && (
                      <>
                        <span>•</span>
                        <span>Skipped: {batch.skipped}</span>
                      </>
                    )}
                    <span>•</span>
                    <span>Created: {new Date(batch.created_at).toLocaleString()}</span>
                  </div>
                </div>

                <div className="flex items-center space-x-2">
                  {batch.status === "RUNNING" && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => pauseMutation.mutate(batch.id)}
                      disabled={pauseMutation.isPending}
                    >
                      Pause
                    </Button>
                  )}
                  {batch.status === "PAUSED" && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => resumeMutation.mutate(batch.id)}
                      disabled={resumeMutation.isPending}
                    >
                      Resume
                    </Button>
                  )}
                  {["QUEUED", "RUNNING", "PAUSED"].includes(batch.status) && (
                    <Button
                      size="sm"
                      variant="ghost"
                      className="text-destructive hover:bg-destructive/10"
                      onClick={() => cancelMutation.mutate(batch.id)}
                      disabled={cancelMutation.isPending}
                    >
                      Cancel
                    </Button>
                  )}
                </div>
              </div>
            </div>
          ))}
        </div>
      </CardContent>
    </Card>
  );
}
