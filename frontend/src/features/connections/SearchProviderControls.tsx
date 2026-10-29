import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { api, type ProviderCapability } from "@/lib/api";

export function SearchProviderControls({
  onChanged,
}: {
  onChanged: () => Promise<void>;
}) {
  const [providers, setProviders] = useState<ProviderCapability[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;
    void api.listSearchProviders().then(
      (items) => {
        if (active) {
          setProviders(items);
          setLoading(false);
        }
      },
      () => {
        if (active) {
          setError("Search provider settings could not be loaded.");
          setLoading(false);
        }
      },
    );
    return () => {
      active = false;
    };
  }, []);

  async function save(
    provider: ProviderCapability,
    change: { enabled: boolean; allowed_scopes?: string[] | null },
  ) {
    const previous = providers;
    setSaving(true);
    setError(null);
    if (change.allowed_scopes !== undefined && change.allowed_scopes !== null) {
      const scopes = change.allowed_scopes;
      setProviders((items) =>
        items.map((item) =>
          item.provider_id === provider.provider_id
            ? { ...item, allowed_scopes: scopes }
            : item,
        ),
      );
    }
    try {
      await api.configureSearchProvider(provider.provider_id, {
        ...change,
        expected_revision: provider.revision,
      });
      setProviders(await api.listSearchProviders());
      await onChanged();
    } catch (err) {
      setProviders(previous);
      setError(
        err instanceof Error ? err.message : "Provider settings could not be saved.",
      );
      // A revision conflict must refresh before the next edit.
      try {
        setProviders(await api.listSearchProviders());
      } catch {
        /* Keep the error visible. */
      }
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-label="Search provider controls" className="space-y-3">
      <p className="font-medium">Search providers for your account</p>
      {loading ? <p role="status">Loading providers…</p> : null}
      {error ? <p role="alert">{error}</p> : null}
      {!loading && !error && providers.length === 0 ? (
        <p>No search providers are registered.</p>
      ) : null}
      {providers.map((provider) => (
        <div key={provider.provider_id} className="rounded border p-3 space-y-2">
          <p className="break-all font-mono text-xs">{provider.provider_id}</p>
          <p className="text-xs text-muted-foreground">
            {provider.test_only ? "Test provider · " : ""}
            {!provider.configured
              ? "Setup required"
              : !provider.enabled
                ? "Disabled for your account"
                : !provider.authorized
                  ? "Restricted for your account"
                  : "Enabled · Workflow unverified"}
          </p>
          <Button
            size="sm"
            variant="outline"
            disabled={saving || !provider.configured}
            aria-label={`${provider.enabled ? "Disable" : "Enable"} provider ${provider.provider_id}`}
            onClick={() => void save(provider, { enabled: !provider.enabled })}
          >
            {provider.enabled ? "Disable provider" : "Enable provider"}
          </Button>
          <fieldset disabled={saving || !provider.enabled || !provider.configured}>
            <legend className="text-xs">Allowed actions</legend>
            {provider.declared_scopes.map((scope) => (
              <label key={scope} className="mr-3 inline-flex items-center gap-1 text-xs">
                <input
                  type="checkbox"
                  checked={provider.allowed_scopes.includes(scope)}
                  onChange={(event) =>
                    void save(provider, {
                      enabled: provider.enabled,
                      allowed_scopes: event.target.checked
                        ? [...provider.allowed_scopes, scope]
                        : provider.allowed_scopes.filter((s) => s !== scope),
                    })
                  }
                />
                {scope === "search"
                  ? "Search jobs"
                  : scope === "inspect_job"
                    ? "Read job details"
                    : scope}
              </label>
            ))}
          </fieldset>
        </div>
      ))}
    </section>
  );
}
