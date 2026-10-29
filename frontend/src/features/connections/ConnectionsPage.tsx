import { useState, useEffect } from "react";
import { SearchProviderControls } from "./SearchProviderControls";
import { SelectedCvProbe } from "./SelectedCvProbe";
import { AtsCapabilitiesPanel } from "./AtsCapabilitiesPanel";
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
import {
  api,
  type ConnectionCapability,
  type CompatibilityMatrixEntry,
  type ConnectionTestResult,
} from "@/lib/api";
import { isWebMcpSupported } from "@/lib/webmcp";

function CheckCircleIcon() {
  return (
    <svg
      className="h-3.5 w-3.5 mt-0.5 shrink-0"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M22 11.08V12a10 10 0 1 1-5.93-9.14" />
      <polyline points="22 4 12 14.01 9 11.01" />
    </svg>
  );
}

function AlertCircleIcon() {
  return (
    <svg
      className="h-3.5 w-3.5 mt-0.5 shrink-0"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <circle cx="12" cy="12" r="10" />
      <line x1="12" y1="8" x2="12" y2="12" />
      <line x1="12" y1="16" x2="12.01" y2="16" />
    </svg>
  );
}

function RefreshIcon({ spinning }: { spinning?: boolean }) {
  return (
    <svg
      className={`h-4 w-4 ${spinning ? "animate-spin" : ""}`}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
      <path d="M3 3v5h5" />
      <path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16" />
      <path d="M16 21h5v-5" />
    </svg>
  );
}

function GlobeIcon() {
  return (
    <svg
      className="h-5 w-5 text-blue-500"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <circle cx="12" cy="12" r="10" />
      <line x1="2" y1="12" x2="22" y2="12" />
      <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z" />
    </svg>
  );
}

function CpuIcon() {
  return (
    <svg
      className="h-5 w-5 text-purple-500"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <rect x="4" y="4" width="16" height="16" rx="2" />
      <rect x="9" y="9" width="6" height="6" />
      <line x1="9" y1="1" x2="9" y2="4" />
      <line x1="15" y1="1" x2="15" y2="4" />
      <line x1="9" y1="20" x2="9" y2="23" />
      <line x1="15" y1="20" x2="15" y2="23" />
      <line x1="20" y1="9" x2="23" y2="9" />
      <line x1="20" y1="14" x2="23" y2="14" />
      <line x1="1" y1="9" x2="4" y2="9" />
      <line x1="1" y1="14" x2="4" y2="14" />
    </svg>
  );
}

function MailIcon() {
  return (
    <svg
      className="h-5 w-5 text-amber-500"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <rect width="20" height="16" x="2" y="4" rx="2" />
      <path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7" />
    </svg>
  );
}

function FileTextIcon() {
  return (
    <svg
      className="h-5 w-5 text-emerald-500"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z" />
      <polyline points="14 2 14 8 20 8" />
      <line x1="16" y1="13" x2="8" y2="13" />
      <line x1="16" y1="17" x2="8" y2="17" />
      <line x1="10" y1="9" x2="8" y2="9" />
    </svg>
  );
}

function ShieldCheckIcon() {
  return (
    <svg
      className="h-5 w-5 text-indigo-500"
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

function MicIcon() {
  return (
    <svg
      className="h-5 w-5 text-rose-500"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
      <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
      <line x1="12" y1="19" x2="12" y2="22" />
    </svg>
  );
}

function PowerOffIcon() {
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
      <path d="M18.36 6.64A9 9 0 0 1 20.77 15" />
      <path d="M6.16 6.16a9 9 0 1 0 12.68 12.68" />
      <path d="M12 2v4" />
      <path d="m2 2 20 20" />
    </svg>
  );
}

export function ConnectionsPage() {
  const [capabilities, setCapabilities] = useState<ConnectionCapability[]>([]);
  const [matrix, setMatrix] = useState<CompatibilityMatrixEntry[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [testingService, setTestingService] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, ConnectionTestResult>>(
    {},
  );

  const [browserWebMcpSupported, setBrowserWebMcpSupported] = useState(false);

  useEffect(() => {
    void loadData();
    setBrowserWebMcpSupported(isWebMcpSupported());
  }, []);

  async function loadData() {
    setIsLoading(true);
    setError(null);
    try {
      const [caps, mat] = await Promise.all([
        api.listConnections(),
        api.getCompatibilityMatrix(),
      ]);
      setCapabilities(caps);
      setMatrix(mat);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Connection status could not be loaded.",
      );
    } finally {
      setIsLoading(false);
    }
  }

  async function handleTest(
    serviceType: string,
    runTest?: () => Promise<ConnectionTestResult>,
  ) {
    setTestingService(serviceType);
    try {
      const result = await (runTest ? runTest() : api.testConnection(serviceType));
      setTestResults((prev) => ({ ...prev, [serviceType]: result }));
      const updatedCaps = await api.listConnections();
      setCapabilities(updatedCaps);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "The provider test could not be completed.",
      );
    } finally {
      setTestingService(null);
    }
  }

  async function handleToggle(serviceType: string, currentEnabled: boolean) {
    try {
      if (currentEnabled) {
        await api.disconnectConnection(serviceType);
      } else {
        await api.configureConnection(serviceType, { enabled: true });
      }
      const updatedCaps = await api.listConnections();
      setCapabilities(updatedCaps);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "The connection change could not be saved.",
      );
    }
  }

  function getServiceIcon(type: string) {
    switch (type) {
      case "search":
      case "brave_search":
        return <GlobeIcon />;
      case "browser":
      case "playwright_mcp":
      case "webmcp":
        return <CpuIcon />;
      case "email":
        return <MailIcon />;
      case "cv_parser":
      case "github":
        return <FileTextIcon />;
      case "models":
        return <ShieldCheckIcon />;
      case "voice":
        return <MicIcon />;
      default:
        return <GlobeIcon />;
    }
  }

  function getTransportLabel(type: string) {
    if (type === "brave_search" || type === "github" || type === "playwright_mcp") {
      return "Remote MCP";
    }
    if (type === "webmcp") {
      return "WebMCP Bridge";
    }
    return "Native Provider";
  }

  function getStatusBadge(cap: ConnectionCapability) {
    const label =
      cap.supported === false
        ? "Setup unavailable"
        : !cap.enabled
          ? "Disabled"
          : cap.status === "degraded"
            ? "Degraded"
            : cap.configured === false
              ? "Setup required"
              : cap.reason === "PROVIDER_DISABLED" || cap.reason === "SCOPE_RESTRICTED"
                ? "Search restricted"
                : cap.test_only === true || cap.metadata.test_only === true
                  ? "Test provider"
                  : cap.operational === true
                    ? "Verified search"
                    : "Workflow unverified";
    return <Badge variant="secondary">{label}</Badge>;
  }

  return (
    <div className="container mx-auto space-y-8 py-6">
      {error ? (
        <p role="alert" className="mb-3 text-status-danger">
          {error}
        </p>
      ) : null}
      <PageHeader
        title="Tools & Connections Center"
        description="Monitor system capability health, configure integrations, and inspect ATS compatibility."
      />
      <AtsCapabilitiesPanel />

      <p className="text-sm text-muted-foreground">
        Enable or disable configured services for your account. Basic diagnostics check
        local health; they do not verify employer form filling or submission. Provider
        credentials are configured by the server administrator. Deployment provider
        changes require a server restart; your enablement and scope restrictions apply
        immediately.
      </p>

      {/* Protocol & Runtime Architecture Summary */}
      <div className="grid gap-3 sm:grid-cols-3">
        <div className="rounded-lg border border-border-subtle bg-surface-subtle p-3 text-xs">
          <div className="font-semibold text-primary">MCP Server Ecosystem</div>
          <div className="text-muted-safe mt-1">
            Each service below reports the providers configured by this deployment.
          </div>
        </div>
        <div className="rounded-lg border border-border-subtle bg-surface-subtle p-3 text-xs">
          <div className="font-semibold text-primary">WebMCP Browser Support</div>
          <div className="mt-1">
            {browserWebMcpSupported ? (
              <span className="text-emerald-600 dark:text-emerald-400 font-medium">
                Active (document.modelContext detected)
              </span>
            ) : (
              <span className="text-muted-safe">
                Native UI fallback active (WebMCP API unavailable)
              </span>
            )}
          </div>
        </div>
        <div className="rounded-lg border border-border-subtle bg-surface-subtle p-3 text-xs">
          <div className="font-semibold text-primary">Employer Site Bridge</div>
          <div className="text-muted-safe mt-1">
            Employer workflows require separate evidence of supported operations.
          </div>
        </div>
      </div>

      {isLoading ? (
        <LoadingState label="Loading connection capabilities and compatibility matrix..." />
      ) : (
        <>
          {/* Capabilities Inventory */}
          <div className="space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-lg font-semibold tracking-tight">
                Active Tool Capabilities
              </h2>
              <Button variant="outline" size="sm" onClick={loadData} className="gap-2">
                <RefreshIcon />
                Refresh Status
              </Button>
            </div>

            <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
              {capabilities.map((cap) => {
                const testResult = testResults[cap.service_type];
                return (
                  <Card
                    key={cap.service_type}
                    role="region"
                    aria-label={cap.name}
                    className="flex flex-col justify-between"
                  >
                    <CardHeader className="pb-3">
                      <div className="flex items-start justify-between gap-2">
                        <div className="flex items-center gap-2">
                          {getServiceIcon(cap.service_type)}
                          <CardTitle className="text-base">{cap.name}</CardTitle>
                        </div>
                        {getStatusBadge(cap)}
                      </div>
                      <div className="flex items-center justify-between pt-1">
                        <CardDescription className="text-xs font-mono uppercase">
                          {cap.service_type}
                        </CardDescription>
                        <span className="rounded bg-accent/10 px-1.5 py-0.5 text-[10px] font-medium text-accent">
                          {getTransportLabel(cap.service_type)}
                        </span>
                      </div>
                    </CardHeader>
                    <CardContent className="space-y-4 text-sm">
                      <div className="space-y-1">
                        <div className="text-xs text-muted-foreground font-medium">
                          Scopes:
                        </div>
                        <div className="flex flex-wrap gap-1">
                          {cap.scopes && cap.scopes.length > 0 ? (
                            cap.scopes.map((s) => (
                              <span
                                key={s}
                                className="inline-block rounded bg-muted px-1.5 py-0.5 text-[10px] font-mono"
                              >
                                {s}
                              </span>
                            ))
                          ) : (
                            <span className="text-xs text-muted-foreground">
                              No verified scopes
                            </span>
                          )}
                        </div>
                      </div>

                      {cap.service_type === "search" && cap.enabled ? (
                        <SearchProviderControls
                          onChanged={async () =>
                            setCapabilities(await api.listConnections())
                          }
                        />
                      ) : null}
                      {cap.providers?.length ? (
                        <p className="text-xs text-muted-foreground">
                          Providers: {cap.providers.join(", ")}
                        </p>
                      ) : null}
                      {cap.reason && (
                        <p className="text-xs text-muted-foreground">
                          {cap.reason === "CONFIGURATION_REQUIRED"
                            ? "Ask the server administrator to configure an approved provider."
                            : cap.reason === "NO_ADAPTER"
                              ? "No executable adapter is installed for this service."
                              : cap.reason === "USER_DISABLED"
                                ? "Disabled for your account."
                                : cap.reason === "PROVIDER_DISABLED"
                                  ? "Your search providers are disabled. Enable a provider to search."
                                  : cap.reason === "SCOPE_RESTRICTED"
                                    ? "Search is restricted by your provider action settings."
                                    : (cap.error_message ?? cap.reason)}
                        </p>
                      )}
                      {typeof cap.metadata.probe_type === "string" && (
                        <p className="text-xs text-muted-foreground">
                          Last test: {cap.metadata.probe_type}
                          {cap.metadata.provenance === "candidate_selected_document"
                            ? " · Selected document only"
                            : ""}
                          {typeof cap.metadata.provider === "string"
                            ? ` · ${cap.metadata.provider}`
                            : ""}
                        </p>
                      )}
                      {cap.last_tested_at && (
                        <p className="text-xs text-muted-foreground">
                          Last diagnostic: {new Date(cap.last_tested_at).toLocaleString()}
                        </p>
                      )}
                      {cap.service_type === "browser" && cap.supported && (
                        <div className="space-y-2 border-t border-border pt-3">
                          <p className="text-xs text-muted-foreground">
                            Inspect and fill a local fixture form using synthetic values.
                            This test never submits a form or verifies live employer
                            support.
                          </p>
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={
                              testingService === "browser" ||
                              !cap.enabled ||
                              cap.configured === false
                            }
                            onClick={() => handleTest("browser", api.testBrowserFixture)}
                          >
                            Test fixture form
                          </Button>
                        </div>
                      )}
                      {cap.service_type === "cv_parser" && cap.supported && (
                        <SelectedCvProbe
                          disabled={!cap.enabled || cap.configured === false}
                          onComplete={async () =>
                            setCapabilities(await api.listConnections())
                          }
                        />
                      )}
                      {testResult && (
                        <div
                          className={`rounded p-2 text-xs flex items-start gap-1.5 ${
                            testResult.success
                              ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                              : "bg-destructive/10 text-destructive"
                          }`}
                        >
                          {testResult.success ? <CheckCircleIcon /> : <AlertCircleIcon />}
                          <div>
                            <div>{testResult.message}</div>
                            {testResult.test_only && (
                              <p>Fixture only · No employer permissions granted</p>
                            )}
                            {testResult.filled_fields != null && (
                              <p>
                                Filled fields: {testResult.filled_fields} · Submission
                                attempts: {testResult.submission_attempts} · External
                                requests: {testResult.external_requests}
                              </p>
                            )}
                            <div className="font-mono text-[10px] mt-0.5">
                              Latency: {testResult.latency_ms}ms
                            </div>
                          </div>
                        </div>
                      )}

                      <div className="flex items-center justify-between pt-2 border-t border-border">
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={
                            testingService === cap.service_type ||
                            !cap.enabled ||
                            cap.supported === false ||
                            cap.configured === false
                          }
                          onClick={() => handleTest(cap.service_type)}
                          className="text-xs"
                        >
                          {testingService === cap.service_type ? (
                            <>
                              <RefreshIcon spinning />
                              <span className="ml-1">Testing...</span>
                            </>
                          ) : (
                            "Test Diagnostic"
                          )}
                        </Button>

                        <Button
                          variant={cap.enabled ? "ghost" : "secondary"}
                          size="sm"
                          disabled={!cap.enabled && cap.supported === false}
                          onClick={() => handleToggle(cap.service_type, cap.enabled)}
                          className="text-xs gap-1"
                        >
                          {cap.enabled ? (
                            <>
                              <PowerOffIcon />
                              <span className="ml-1">Disable</span>
                            </>
                          ) : (
                            "Enable"
                          )}
                        </Button>
                      </div>
                    </CardContent>
                  </Card>
                );
              })}
            </div>
          </div>

          {/* Published ATS Compatibility Matrix */}
          <div className="space-y-4 pt-4">
            <h2 className="text-lg font-semibold tracking-tight">
              ATS Compatibility Matrix
            </h2>
            <Card>
              <CardContent className="p-0">
                <div
                  className="overflow-x-auto"
                  tabIndex={0}
                  role="region"
                  aria-label="ATS compatibility table"
                >
                  <table className="w-full text-left text-sm">
                    <thead className="bg-muted/50 text-xs uppercase tracking-wider text-muted-foreground border-b border-border">
                      <tr>
                        <th className="py-3 px-4 font-medium">ATS Portal</th>
                        <th className="py-3 px-4 font-medium">Direct Fill</th>
                        <th className="py-3 px-4 font-medium">Questionnaire</th>
                        <th className="py-3 px-4 font-medium">File Upload</th>
                        <th className="py-3 px-4 font-medium">Tracking</th>
                        <th className="py-3 px-4 font-medium">Operational Notes</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border">
                      {matrix.map((entry) => (
                        <tr key={entry.ats_name} className="hover:bg-muted/20">
                          <td className="py-3 px-4 font-semibold text-foreground">
                            {entry.ats_name}
                          </td>
                          <td className="py-3 px-4">
                            {entry.direct_fill ? (
                              <Badge className="bg-emerald-500/10 text-emerald-600 text-xs">
                                Yes
                              </Badge>
                            ) : (
                              <Badge variant="outline" className="text-xs">
                                No
                              </Badge>
                            )}
                          </td>
                          <td className="py-3 px-4">
                            {entry.questionnaire_fill ? (
                              <Badge className="bg-emerald-500/10 text-emerald-600 text-xs">
                                Yes
                              </Badge>
                            ) : (
                              <Badge variant="outline" className="text-xs">
                                No
                              </Badge>
                            )}
                          </td>
                          <td className="py-3 px-4">
                            {entry.file_upload ? (
                              <Badge className="bg-emerald-500/10 text-emerald-600 text-xs">
                                Yes
                              </Badge>
                            ) : (
                              <Badge variant="outline" className="text-xs">
                                No
                              </Badge>
                            )}
                          </td>
                          <td className="py-3 px-4">
                            {entry.status_tracking ? (
                              <Badge className="bg-emerald-500/10 text-emerald-600 text-xs">
                                Supported
                              </Badge>
                            ) : (
                              <Badge variant="outline" className="text-xs">
                                Manual
                              </Badge>
                            )}
                          </td>
                          <td className="py-3 px-4 text-xs text-muted-foreground max-w-xs">
                            {entry.notes}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </CardContent>
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
