import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

export function AtsCapabilitiesPanel() {
  const capabilities = useQuery({
    queryKey: ["ats-capabilities"],
    queryFn: api.getAtsCapabilities,
    retry: false,
  });
  return (
    <section
      aria-label="ATS fixture compatibility"
      className="rounded-lg border border-border p-4"
    >
      <h2 className="font-semibold">ATS fixture compatibility</h2>
      <p className="text-sm text-secondary">
        Fixture coverage is separate from live employer support. Login, OTP and CAPTCHA
        require your input.
      </p>
      {capabilities.isError ? (
        <p>Compatibility measurements unavailable.</p>
      ) : (
        <ul className="mt-3 space-y-2">
          {capabilities.data?.providers.map((provider) => (
            <li key={provider.provider}>
              <strong>{provider.provider}</strong>:{" "}
              {provider.fixture_verified
                ? `${provider.fixture_cases_passed}/${provider.fixture_cases_total} fixture scenarios verified`
                : "Fixture coverage not verified"}
              . Live employer coverage: not measured.
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
