/**
 * Wizard step 3 — locations and remote type (sub-plan 2.6.3).
 *
 * Locations are free-form strings; the remote scope is a
 * closed enum rendered as a radio group (one choice from
 * a small set is a radio group's exact use case). A
 * non-global scope requires at least one location.
 */

import { useState } from "react";

import { ErrorSummary, TextField } from "../components/Field";
import { REMOTE_SCOPES } from "../types";
import type { OnboardingDraft } from "../types";
import type { FieldErrors } from "../validation";

interface StepLocationsProps {
  readonly draft: OnboardingDraft;
  readonly errors: FieldErrors;
  readonly onUpdate: (patch: Partial<OnboardingDraft>) => void;
}

export function StepLocations({ draft, errors, onUpdate }: StepLocationsProps) {
  const [newLocation, setNewLocation] = useState("");

  const addLocation = () => {
    const location = newLocation.trim();
    setNewLocation("");
    if (!location || draft.locations.includes(location)) return;
    onUpdate({ locations: [...draft.locations, location] });
  };

  const removeLocation = (index: number) => {
    onUpdate({
      locations: draft.locations.filter((_, i) => i !== index),
    });
  };

  const updateLocation = (index: number, value: string) => {
    onUpdate({
      locations: draft.locations.map((location, i) => (i === index ? value : location)),
    });
  };

  return (
    <section aria-labelledby="step-locations-heading">
      <h2 id="step-locations-heading" className="mb-1 text-lg font-semibold">
        Where will you work?
      </h2>
      <p className="mb-4 text-sm text-secondary">
        Add the locations you would work in, then choose how far from them a posting may
        be.
      </p>

      <ErrorSummary errors={pickLocationErrors(errors)} />

      <form
        onSubmit={(event) => {
          event.preventDefault();
          addLocation();
        }}
        className="mb-4"
      >
        <TextField
          id="new-location"
          label="Location"
          hint="City or region, for example: Cairo"
          value={newLocation}
          onChange={(event) => setNewLocation(event.target.value)}
          error={errors.locations}
        />
        <button
          type="submit"
          className="rounded-md border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-sunken"
        >
          Add location
        </button>
      </form>

      {draft.locations.length === 0 ? (
        <p className="mb-4 rounded-lg border border-dashed border-border p-6 text-center text-sm text-secondary">
          No locations yet.
        </p>
      ) : (
        <ul className="mb-4 flex flex-col gap-2" data-testid="location-list">
          {draft.locations.map((location, index) => (
            <li key={`${location}-${index}`} className="flex items-end gap-2">
              <div className="flex-1">
                <TextField
                  id={`location-${index}`}
                  label={`Location ${index + 1}`}
                  value={location}
                  error={errors[`location-${index}`]}
                  onChange={(event) => updateLocation(index, event.target.value)}
                />
              </div>
              <button
                type="button"
                onClick={() => removeLocation(index)}
                className="mb-1 rounded-md border border-border px-2 py-1.5 text-xs font-medium hover:bg-surface-sunken"
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}

      <fieldset className="mb-4">
        <legend className="mb-2 text-sm font-medium">Remote type</legend>
        <ul className="flex flex-col gap-2">
          {REMOTE_SCOPES.map((scope) => {
            const id = `remote-scope-${scope.value}`;
            return (
              <li
                key={scope.value}
                className="rounded-lg border border-border-subtle p-3"
              >
                <div className="flex items-center gap-2">
                  <input
                    id={id}
                    type="radio"
                    name="remote-scope"
                    value={scope.value}
                    checked={draft.remoteScope === scope.value}
                    onChange={() => onUpdate({ remoteScope: scope.value })}
                    className="h-4 w-4"
                  />
                  <label htmlFor={id} className="text-sm font-medium">
                    {scope.label}
                  </label>
                </div>
                <p className="mt-1 text-xs text-muted-safe">{scope.description}</p>
              </li>
            );
          })}
        </ul>
      </fieldset>
    </section>
  );
}

function pickLocationErrors(errors: FieldErrors): FieldErrors {
  const picked: FieldErrors = {};
  if (errors.locations) picked.locations = errors.locations;
  for (const [key, value] of Object.entries(errors)) {
    if (key.startsWith("location-")) picked[key] = value;
  }
  return picked;
}
