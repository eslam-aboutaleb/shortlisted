import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { Switch } from "@/components/ui/switch";

import { readOptions, writeOptions, type OptionsPatch } from "./options";

const FEED_LABELS: Record<string, string> = {
  remotive: "Remotive",
  arbeitnow: "Arbeitnow",
  remoteok: "Remote OK",
  himalayas: "Himalayas",
  weworkremotely: "We Work Remotely",
  wuzzuf: "Wuzzuf (experimental)",
  bayt: "Bayt (experimental)",
};

/** Job sources and the scopes an agent connection holds, kept in the database. */
export function OptionsPanel() {
  const client = useQueryClient();
  const options = useQuery({
    queryKey: ["dashboard-options"],
    queryFn: readOptions,
    retry: false,
  });
  const save = useMutation({
    mutationFn: (patch: OptionsPatch) => writeOptions(patch),
    onSuccess: (saved) => client.setQueryData(["dashboard-options"], saved),
  });

  return (
    <section
      aria-label="Job sources and agent access"
      className="rounded-lg border border-border p-4"
    >
      <h2 className="font-semibold">Job sources and agent access</h2>
      {options.isError ? (
        <p>These options are unavailable.</p>
      ) : !options.data ? (
        <p>Loading options…</p>
      ) : (
        <>
          <h3 className="mt-3 text-sm font-medium">Free job feeds</h3>
          <ul className="mt-1 space-y-1">
            {options.data.feeds.map((feed) => (
              <li key={feed.name} className="flex items-center justify-between text-sm">
                <span>{FEED_LABELS[feed.name] ?? feed.name}</span>
                <Switch
                  aria-label={`${FEED_LABELS[feed.name] ?? feed.name} feed`}
                  checked={feed.enabled}
                  disabled={save.isPending}
                  onCheckedChange={(on) => save.mutate({ feeds: { [feed.name]: on } })}
                />
              </li>
            ))}
          </ul>
          <h3 className="mt-3 text-sm font-medium">What a connected agent may do</h3>
          <ul className="mt-1 space-y-1">
            {options.data.mcp.scopes.map((item) => (
              <li key={item.scope} className="flex items-center justify-between text-sm">
                <span>
                  <code>{item.scope}</code>
                  {item.locked ? " (off until autopilot is enabled)" : ""}
                </span>
                <Switch
                  aria-label={`${item.scope} scope`}
                  checked={item.enabled}
                  disabled={item.locked || save.isPending}
                  onCheckedChange={(on) =>
                    save.mutate({ mcp_scopes: { [item.scope]: on } })
                  }
                />
              </li>
            ))}
          </ul>
          {save.isError ? <p role="alert">The change was not saved.</p> : null}
        </>
      )}
    </section>
  );
}
