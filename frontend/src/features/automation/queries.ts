import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  ApiProblem,
  type AutomationPolicyCreate,
  type BatchStartRequest,
} from "@/lib/api";

export const AUTOMATION_KEYS = {
  policy: ["automation", "policy"] as const,
  batches: ["automation", "batches"] as const,
  batch: (id: string) => ["automation", "batches", id] as const,
  batchItems: (id: string) => ["automation", "batches", id, "items"] as const,
};

export function useAutomationCapabilities() {
  return useQuery({
    queryKey: ["automation", "capabilities"],
    queryFn: api.getAutomationCapabilities,
    retry: false,
  });
}

export function useAutomationPolicy() {
  return useQuery({
    queryKey: AUTOMATION_KEYS.policy,
    queryFn: () => api.getAutomationPolicy(),
    retry: (failureCount, error: unknown) => {
      // 404 indicates no policy has been created yet
      if (error instanceof ApiProblem && error.status === 404) return false;
      return failureCount < 2;
    },
  });
}

export function useCreatePolicy() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: AutomationPolicyCreate) => api.createAutomationPolicy(data),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: AUTOMATION_KEYS.policy });
    },
  });
}

export function usePausePolicy() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.pauseAutomationPolicy(),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: AUTOMATION_KEYS.policy });
    },
  });
}

export function useRevokePolicy() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.revokeAutomationPolicy(),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: AUTOMATION_KEYS.policy });
    },
  });
}

export function useBatchRuns() {
  return useQuery({
    queryKey: AUTOMATION_KEYS.batches,
    queryFn: () => api.listBatches(),
    refetchInterval: 5000,
  });
}

export function useBatch(id: string) {
  return useQuery({
    queryKey: AUTOMATION_KEYS.batch(id),
    queryFn: () => api.getBatch(id),
    enabled: Boolean(id),
  });
}

export function useBatchItems(id: string) {
  return useQuery({
    queryKey: AUTOMATION_KEYS.batchItems(id),
    queryFn: () => api.getBatchItems(id),
    enabled: Boolean(id),
  });
}

export function useStartBatch() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: BatchStartRequest) => api.startBatch(data),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: AUTOMATION_KEYS.batches });
    },
  });
}

export function usePauseBatch() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.pauseBatch(id),
    onSuccess: (_, id) => {
      void qc.invalidateQueries({ queryKey: AUTOMATION_KEYS.batch(id) });
      void qc.invalidateQueries({ queryKey: AUTOMATION_KEYS.batches });
    },
  });
}

export function useCancelBatch() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.cancelBatch(id),
    onSuccess: (_, id) => {
      void qc.invalidateQueries({ queryKey: AUTOMATION_KEYS.batch(id) });
      void qc.invalidateQueries({ queryKey: AUTOMATION_KEYS.batches });
    },
  });
}

export function useResumeBatch() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.resumeBatch(id),
    onSuccess: (_, id) => {
      void qc.invalidateQueries({ queryKey: AUTOMATION_KEYS.batch(id) });
      void qc.invalidateQueries({ queryKey: AUTOMATION_KEYS.batches });
    },
  });
}
