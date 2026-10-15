/**
 * Profile (spec §20, §21).
 *
 * The extracted profile plus the career facts behind it. The
 * page's job is to make the boundary visible: everything here was
 * read out of the candidate's own documents, and each fact still
 * points at the passage it came from. A fact the candidate does
 * not want sent on applications says so, and the list of facts
 * that may be used is shown rather than assumed.
 *
 * The page is also where the candidate takes ownership of what was
 * extracted. They can correct their own details and each fact, and
 * the server keeps what never moves: a correction is the
 * candidate's own statement about a fact, shown beside the passage
 * it does not change, and origin, confidence, evidence and
 * category stay provenance the candidate cannot rewrite.
 */

import { useMemo, useState } from "react";

import { PageHeader } from "@/components/layout/AppShell";
import { EmptyState, ErrorState, LoadingState } from "@/components/ui/page-states";
import { StatusBadge } from "@/components/ui/status-badge";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  ApiProblem,
  type CandidateProfile,
  type CareerFact,
  type FactEditPayload,
  type ProfileEditPayload,
} from "@/lib/api";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";

import { ReadinessNotice } from "@/features/shared/ReadinessNotice";

const RESOURCE_STALE_MS = 30_000;

function useProfile() {
  return useQuery({
    queryKey: ["profile"],
    queryFn: () => api.getProfile(),
    staleTime: RESOURCE_STALE_MS,
  });
}

function useFacts() {
  return useQuery({
    queryKey: ["career-facts"],
    queryFn: () => api.listCareerFacts(),
    staleTime: RESOURCE_STALE_MS,
  });
}

/** "2021-01" -> "Jan 2021"; a date the posting never stated stays null. */
export function formatMonth(value: string | null): string | null {
  if (value === null || value.length < 7) return null;
  const date = new Date(`${value.slice(0, 7)}-01T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleDateString("en-US", {
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}

/**
 * The 404 the API answers a profile read with before a CV has been
 * uploaded: "no profile yet; upload a CV first" is the documented
 * empty state, not a failure, so the page renders its own empty
 * guidance instead of an error the candidate cannot act on.
 */
function isNoProfileYet(error: unknown): boolean {
  return error instanceof ApiProblem && error.status === 404 && error.code === "profile";
}

/**
 * Where a fact came from, in words.
 *
 * The backend sends "cv", not "resume"; naming the wrong source
 * would attribute a fact to a document the candidate never
 * uploaded. Anything outside the known set is shown by its own
 * value rather than guessed at.
 */
function originLabel(origin: string): string {
  switch (origin) {
    case "cv":
      return "Read from your CV";
    case "user":
      return "Your own statement";
    case "derived":
      return "Derived from a CV fact";
    case "default":
      return "Placeholder value";
    default:
      return `Origin: ${origin}`;
  }
}

export function ProfilePage() {
  const profile = useProfile();
  const facts = useFacts();

  // Which fact's correction editor and delete confirmation are open. Both are
  // keyed by id and only one is ever active, so opening one closes any other -
  // and a "Delete this fact" click never opens the correction editor.
  const [editorId, setEditorId] = useState<string | null>(null);
  const [deleteId, setDeleteId] = useState<string | null>(null);

  const grouped = useMemo(() => {
    const byCategory = new Map<string, CareerFact[]>();
    for (const fact of facts.data ?? []) {
      const bucket = byCategory.get(fact.category) ?? [];
      bucket.push(fact);
      byCategory.set(fact.category, bucket);
    }
    return [...byCategory.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [facts.data]);

  if (profile.isPending || facts.isPending) {
    return (
      <>
        <PageHeader title="Profile" description="Loading your profile." />
        <LoadingState label="Loading your profile" />
      </>
    );
  }

  if (profile.error && !isNoProfileYet(profile.error)) {
    return (
      <>
        <PageHeader title="Profile" description="Your profile could not be loaded." />
        <ErrorState error={profile.error} />
      </>
    );
  }

  const details = profile.data;

  return (
    <>
      <PageHeader
        title="Profile"
        description="What your CV said, what you corrected, and the passage each fact came from."
      />
      <ReadinessNotice />

      {details ? <DetailsSection details={details} /> : null}

      {facts.error ? <ErrorState error={facts.error} /> : null}

      {/* The standing boundary for the facts: a correction rewrites what a fact
          says, and nothing about the passage it came from or whether
          applications may use it changes unless the candidate says so. */}
      <p className="mb-4 text-sm text-secondary">
        Each fact keeps the passage it came from. A correction you save is your own
        statement: it changes what the fact says, not the passage, and not whether
        applications may use it.
      </p>

      {grouped.length === 0 ? (
        <EmptyState
          title="No career facts"
          description="Upload your CV to extract facts. Each one keeps a link to the passage it came from."
        />
      ) : null}

      {grouped.map(([category, entries]) => (
        <section
          key={category}
          aria-label={`${category} facts`}
          className="mb-6 rounded-lg border border-border-subtle p-4"
        >
          <h2 className="text-sm font-semibold capitalize">{category}</h2>
          <ul className="mt-3 space-y-4">
            {entries.map((fact) => (
              <CareerFactRow
                key={fact.id}
                fact={fact}
                editing={editorId === fact.id}
                deleting={deleteId === fact.id}
                onCorrect={() => {
                  setEditorId(fact.id);
                  setDeleteId(null);
                }}
                onDelete={() => {
                  setDeleteId(fact.id);
                  setEditorId(null);
                }}
                onCloseEditor={() => setEditorId(null)}
                onCloseDelete={() => setDeleteId(null)}
              />
            ))}
          </ul>
        </section>
      ))}
    </>
  );
}

/** The candidate's contact details, read from the CV and correctable in place. */
function DetailsSection({ details }: { details: CandidateProfile }) {
  const [editing, setEditing] = useState(false);
  const [saved, setSaved] = useState(false);

  return (
    <section
      aria-label="Your details"
      className="mb-6 rounded-lg border border-border-subtle p-4"
    >
      <h2 className="text-sm font-semibold">Your details</h2>
      <dl className="mt-3 grid gap-3 sm:grid-cols-2">
        <Field term="Name">{details.full_name}</Field>
        <Field term="Email">{details.email}</Field>
        <Field term="Phone">{details.phone ?? "Not stated"}</Field>
        <Field term="Headline">{details.headline ?? "Not stated"}</Field>
        <Field term="Location">
          {[details.location_city, details.location_country]
            .filter((part): part is string => part !== null && part.length > 0)
            .join(", ") || "Not stated"}
        </Field>
        <Field term="Links">
          {details.links.length > 0 ? (
            <ul>
              {details.links.map((link) => (
                <li key={link} className="break-all">
                  {link}
                </li>
              ))}
            </ul>
          ) : (
            "None"
          )}
        </Field>
      </dl>
      {details.summary ? <p className="mt-3 text-sm">{details.summary}</p> : null}
      <p className="mt-3 text-xs text-secondary">
        Read from your CV when you uploaded it. A correction you save here is your own
        statement: it replaces the extracted value, and does not change the CV this
        profile came from.
      </p>
      <div className="mt-3 flex items-center gap-3">
        <button
          type="button"
          onClick={() => {
            setEditing((was) => !was);
            setSaved(false);
          }}
          className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
        >
          Edit details
        </button>
        {saved && !editing ? (
          <span role="status" className="text-sm text-status-success">
            Your details were saved.
          </span>
        ) : null}
      </div>

      {editing ? (
        <DetailsEditor
          details={details}
          onCancel={() => setEditing(false)}
          onSaved={() => {
            setEditing(false);
            setSaved(true);
          }}
        />
      ) : null}
    </section>
  );
}

/**
 * The profile edit form.
 *
 * A PUT is a full replacement, so an empty optional field travels as
 * null - the candidate stating they do not have one of these - rather
 * than being omitted and left to the server to guess at. Email and
 * name are checked here rather than round-tripped, so a refused save
 * cannot throw away the values already typed.
 */
function DetailsEditor({
  details,
  onCancel,
  onSaved,
}: {
  details: CandidateProfile;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const client = useQueryClient();
  const [fullName, setFullName] = useState(details.full_name);
  const [email, setEmail] = useState(details.email);
  const [phone, setPhone] = useState(details.phone ?? "");
  const [city, setCity] = useState(details.location_city ?? "");
  const [country, setCountry] = useState(details.location_country ?? "");
  const [headline, setHeadline] = useState(details.headline ?? "");
  const [summary, setSummary] = useState(details.summary ?? "");
  const [linksText, setLinksText] = useState(details.links.join("\n"));
  const [invalid, setInvalid] = useState(false);

  const save = useMutation({
    mutationFn: (payload: ProfileEditPayload) => api.updateProfile(payload),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["profile"] });
      void client.invalidateQueries({ queryKey: ["career-facts"] });
      onSaved();
    },
  });

  const onSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    if (fullName.trim() === "" || email.trim() === "") {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    save.mutate({
      full_name: fullName.trim(),
      email: email.trim(),
      phone: phone.trim() || null,
      location_city: city.trim() || null,
      location_country: country.trim() || null,
      headline: headline.trim() || null,
      summary: summary.trim() || null,
      links: linksText
        .split("\n")
        .map((link) => link.trim())
        .filter((link) => link.length > 0),
    });
  };

  return (
    <form
      role="form"
      aria-label="Edit your details"
      onSubmit={onSubmit}
      noValidate
      className="mt-3 grid gap-3 sm:grid-cols-2"
    >
      {invalid ? (
        <p role="alert" className="text-sm text-status-danger sm:col-span-2">
          A profile needs a name and an email.
        </p>
      ) : null}

      <LabelledField id="profile-edit-full-name" label="Full name">
        <Input
          id="profile-edit-full-name"
          value={fullName}
          required
          onChange={(event) => setFullName(event.target.value)}
        />
      </LabelledField>
      <LabelledField id="profile-edit-email" label="Email">
        <Input
          id="profile-edit-email"
          type="email"
          value={email}
          required
          onChange={(event) => setEmail(event.target.value)}
        />
      </LabelledField>
      <LabelledField id="profile-edit-phone" label="Phone">
        <Input
          id="profile-edit-phone"
          value={phone}
          onChange={(event) => setPhone(event.target.value)}
        />
      </LabelledField>
      <LabelledField id="profile-edit-city" label="City">
        <Input
          id="profile-edit-city"
          value={city}
          onChange={(event) => setCity(event.target.value)}
        />
      </LabelledField>
      <LabelledField id="profile-edit-country" label="Country">
        <Input
          id="profile-edit-country"
          value={country}
          onChange={(event) => setCountry(event.target.value)}
        />
      </LabelledField>
      <LabelledField id="profile-edit-headline" label="Headline">
        <Input
          id="profile-edit-headline"
          value={headline}
          onChange={(event) => setHeadline(event.target.value)}
        />
      </LabelledField>
      <LabelledField id="profile-edit-summary" label="Summary" className="sm:col-span-2">
        <Textarea
          id="profile-edit-summary"
          value={summary}
          rows={3}
          onChange={(event) => setSummary(event.target.value)}
        />
      </LabelledField>
      <LabelledField
        id="profile-edit-links"
        label="Links (one per line)"
        className="sm:col-span-2"
      >
        <Textarea
          id="profile-edit-links"
          value={linksText}
          rows={3}
          onChange={(event) => setLinksText(event.target.value)}
        />
      </LabelledField>

      <div className="flex items-center gap-2 sm:col-span-2">
        <button
          type="submit"
          disabled={save.isPending}
          className="rounded-md bg-accent px-4 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:opacity-50"
        >
          Save changes
        </button>
        <button
          type="button"
          onClick={onCancel}
          className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
        >
          Cancel
        </button>
      </div>

      {save.isPending ? (
        <p role="status" className="text-sm text-secondary sm:col-span-2">
          Saving…
        </p>
      ) : null}
      {save.error ? (
        <div className="sm:col-span-2">
          <ErrorState error={save.error} />
        </div>
      ) : null}
    </form>
  );
}

/**
 * One career fact, with its correction editor and delete confirmation.
 *
 * Editing and deleting are driven by the page's single-keyed state, so
 * only one fact is ever open at a time, and a "Delete this fact" click
 * never opens the correction editor.
 */
function CareerFactRow({
  fact,
  editing,
  deleting,
  onCorrect,
  onDelete,
  onCloseEditor,
  onCloseDelete,
}: {
  fact: CareerFact;
  editing: boolean;
  deleting: boolean;
  onCorrect: () => void;
  onDelete: () => void;
  onCloseEditor: () => void;
  onCloseDelete: () => void;
}) {
  // The one-shot confirmation that a saved correction landed while its
  // passage did not. It lives here, after the editor has closed, rather
  // than inside the editor, which is gone by the time it can be shown.
  const [savedCorrection, setSavedCorrection] = useState(false);

  return (
    <li className="border-b border-border-subtle pb-4 last:border-b-0 last:pb-0">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="font-medium">
          {fact.title}
          {fact.organization ? (
            <span className="font-normal text-secondary">{` — ${fact.organization}`}</span>
          ) : null}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status="info">{originLabel(fact.origin)}</StatusBadge>
          <StatusBadge status={fact.allowed_for_application ? "success" : "action"}>
            {fact.allowed_for_application ? "Used on applications" : "Never sent"}
          </StatusBadge>
        </div>
      </div>
      <p className="mt-1 text-xs text-secondary">
        {originLabel(fact.origin)}
        {fact.started_on
          ? ` · ${formatMonth(fact.started_on)} to ${
              fact.is_current ? "present" : (formatMonth(fact.ended_on) ?? "unknown")
            }`
          : ""}
        {fact.months_duration !== null ? ` · ${fact.months_duration} months` : ""}
      </p>
      {fact.description ? <p className="mt-1 text-sm">{fact.description}</p> : null}
      {fact.evidence.length > 0 ? (
        <details className="mt-2">
          <summary className="cursor-pointer text-sm font-medium">
            Where this came from
          </summary>
          <EvidenceList spans={fact.evidence} />
          <p className="mt-1 text-xs text-secondary">
            {`Extraction confidence: ${Math.round(fact.confidence * 100)}%`}
          </p>
        </details>
      ) : (
        <NoPassageAttached />
      )}

      {savedCorrection && !editing ? (
        <p role="status" className="mt-2 text-sm text-status-success">
          Your correction was saved. The passage it came from is unchanged.
        </p>
      ) : null}

      {editing ? (
        <CorrectionEditor
          fact={fact}
          onCancel={onCloseEditor}
          onSaved={() => {
            onCloseEditor();
            setSavedCorrection(true);
          }}
        />
      ) : null}

      {deleting ? <DeleteFactPanel fact={fact} onClose={onCloseDelete} /> : null}

      <div className="mt-2 flex gap-2">
        {editing ? null : (
          <button
            type="button"
            onClick={() => {
              setSavedCorrection(false);
              onCorrect();
            }}
            className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
          >
            Correct this fact
          </button>
        )}
        {deleting ? null : (
          <button
            type="button"
            onClick={() => {
              setSavedCorrection(false);
              onDelete();
            }}
            className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
          >
            Delete this fact
          </button>
        )}
      </div>
    </li>
  );
}

/**
 * The per-fact correction editor, with the passage in view.
 *
 * The PATCH is partial by design: only what the candidate actually
 * changed travels. An untouched field is omitted, so the server
 * leaves the stored value alone; a cleared text field is sent as "",
 * and a cleared date or duration as an explicit null - never the
 * empty string the server would have to guess at. `origin`,
 * `confidence`, `evidence` and `category` are absent from the payload
 * on purpose, so a write here cannot rewrite a fact's provenance.
 */
function CorrectionEditor({
  fact,
  onCancel,
  onSaved,
}: {
  fact: CareerFact;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const client = useQueryClient();
  const [title, setTitle] = useState(fact.title);
  const [organization, setOrganization] = useState(fact.organization ?? "");
  const [description, setDescription] = useState(fact.description ?? "");
  const [startedOn, setStartedOn] = useState(
    fact.started_on ? fact.started_on.slice(0, 10) : "",
  );
  const [endedOn, setEndedOn] = useState(fact.ended_on ? fact.ended_on.slice(0, 10) : "");
  const [monthsDuration, setMonthsDuration] = useState(
    fact.months_duration === null ? "" : String(fact.months_duration),
  );
  const [isCurrent, setIsCurrent] = useState(fact.is_current);
  const [allowedForApplication, setAllowedForApplication] = useState(
    fact.allowed_for_application,
  );
  const [invalid, setInvalid] = useState(false);

  const save = useMutation({
    mutationFn: (payload: FactEditPayload) => api.updateCareerFact(fact.id, payload),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["profile"] });
      void client.invalidateQueries({ queryKey: ["career-facts"] });
      onSaved();
    },
  });

  const onSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    if (title.trim() === "") {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    // Title always travels: it is what the fact says, and a blank one is
    // refused above rather than sent.
    const payload: FactEditPayload = { title: title.trim() };
    if (organization.trim() !== (fact.organization ?? "")) {
      payload.organization = organization.trim();
    }
    if (description.trim() !== (fact.description ?? "")) {
      payload.description = description.trim();
    }
    const startedStored = fact.started_on ? fact.started_on.slice(0, 10) : "";
    if (startedOn !== startedStored) {
      // A date the form no longer holds was explicitly cleared: it is null,
      // not the empty string, because "no start date" and "a blank start
      // date" are different things to the server.
      payload.started_on = startedOn === "" ? null : startedOn;
    }
    const endedStored = fact.ended_on ? fact.ended_on.slice(0, 10) : "";
    if (endedOn !== endedStored) {
      payload.ended_on = endedOn === "" ? null : endedOn;
    }
    const monthsStored =
      fact.months_duration === null ? "" : String(fact.months_duration);
    if (monthsDuration.trim() !== monthsStored) {
      payload.months_duration =
        monthsDuration.trim() === "" ? null : Number(monthsDuration);
    }
    // The two flags travel only when flipped: an unchanged box is not restated,
    // so an edit to the text cannot quietly re-permit the fact.
    if (allowedForApplication !== fact.allowed_for_application) {
      payload.allowed_for_application = allowedForApplication;
    }
    if (isCurrent !== fact.is_current) {
      payload.is_current = isCurrent;
    }
    save.mutate(payload);
  };

  return (
    <div className="mt-3">
      {/* The passage in full, beside the form that rewrites what the fact says.
          A correction is the candidate's own statement, and it is written with
          the evidence it does NOT touch shown right there beside it. */}
      {fact.evidence.length > 0 ? (
        <div>
          <h3 className="text-sm font-medium">The passage this came from</h3>
          <EvidenceList spans={fact.evidence} />
          <p className="mt-1 text-xs text-secondary">
            Your correction does not change this passage.
          </p>
        </div>
      ) : (
        <NoPassageAttached />
      )}

      <form
        role="form"
        aria-label="Correct this fact"
        onSubmit={onSubmit}
        noValidate
        className="mt-3 grid gap-3 sm:grid-cols-2"
      >
        {invalid ? (
          <p role="alert" className="text-sm text-status-danger sm:col-span-2">
            A fact needs something to say.
          </p>
        ) : null}

        <LabelledField id={`correct-title-${fact.id}`} label="Title">
          <Input
            id={`correct-title-${fact.id}`}
            value={title}
            required
            onChange={(event) => setTitle(event.target.value)}
          />
        </LabelledField>
        <LabelledField id={`correct-organization-${fact.id}`} label="Organization">
          <Input
            id={`correct-organization-${fact.id}`}
            value={organization}
            onChange={(event) => setOrganization(event.target.value)}
          />
        </LabelledField>
        <LabelledField
          id={`correct-description-${fact.id}`}
          label="Description"
          className="sm:col-span-2"
        >
          <Textarea
            id={`correct-description-${fact.id}`}
            value={description}
            rows={3}
            onChange={(event) => setDescription(event.target.value)}
          />
        </LabelledField>

        <div>
          <label
            htmlFor={`correct-started-${fact.id}`}
            className="mb-1 block text-sm font-medium"
          >
            Started
          </label>
          <div className="flex items-center gap-2">
            <Input
              id={`correct-started-${fact.id}`}
              type="date"
              value={startedOn}
              onChange={(event) => setStartedOn(event.target.value)}
            />
            {startedOn !== "" ? (
              <button
                type="button"
                onClick={() => setStartedOn("")}
                className="rounded-md border border-border px-2 py-1 text-xs font-medium hover:bg-surface-hover"
              >
                Clear start
              </button>
            ) : null}
          </div>
        </div>
        <div>
          <label
            htmlFor={`correct-ended-${fact.id}`}
            className="mb-1 block text-sm font-medium"
          >
            Ended
          </label>
          <div className="flex items-center gap-2">
            <Input
              id={`correct-ended-${fact.id}`}
              type="date"
              value={endedOn}
              onChange={(event) => setEndedOn(event.target.value)}
            />
            {endedOn !== "" ? (
              <button
                type="button"
                onClick={() => setEndedOn("")}
                className="rounded-md border border-border px-2 py-1 text-xs font-medium hover:bg-surface-hover"
              >
                Clear end
              </button>
            ) : null}
          </div>
        </div>

        <div className="max-w-xs">
          <LabelledField id={`correct-duration-${fact.id}`} label="Duration in months">
            <Input
              id={`correct-duration-${fact.id}`}
              type="number"
              inputMode="numeric"
              min={0}
              value={monthsDuration}
              onChange={(event) => setMonthsDuration(event.target.value)}
            />
          </LabelledField>
        </div>

        <div className="flex flex-col gap-2 sm:col-span-2">
          <div className="flex items-center gap-2">
            <input
              id={`correct-current-${fact.id}`}
              type="checkbox"
              checked={isCurrent}
              onChange={(event) => setIsCurrent(event.target.checked)}
            />
            <label htmlFor={`correct-current-${fact.id}`} className="text-sm">
              This role is current
            </label>
          </div>
          <div className="flex items-center gap-2">
            <input
              id={`correct-allowed-${fact.id}`}
              type="checkbox"
              checked={allowedForApplication}
              onChange={(event) => setAllowedForApplication(event.target.checked)}
            />
            <label htmlFor={`correct-allowed-${fact.id}`} className="text-sm">
              Applications may use this fact
            </label>
          </div>
        </div>

        <p className="text-xs text-secondary sm:col-span-2">
          Your correction is your own statement about this fact. It does not become part
          of your CV, it does not replace the passage above, and it does not change
          whether applications may use this fact unless you change that box yourself.
        </p>

        <div className="flex items-center gap-2 sm:col-span-2">
          <button
            type="submit"
            disabled={save.isPending}
            className="rounded-md bg-accent px-4 py-1.5 text-sm font-medium text-accent-text hover:bg-accent-hover disabled:opacity-50"
          >
            Save correction
          </button>
          <button
            type="button"
            onClick={onCancel}
            className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
          >
            Cancel
          </button>
        </div>

        {save.isPending ? (
          <p role="status" className="text-sm text-secondary sm:col-span-2">
            Saving…
          </p>
        ) : null}
        {save.error ? (
          <div className="sm:col-span-2">
            <ErrorState error={save.error} />
          </div>
        ) : null}
      </form>
    </div>
  );
}

/**
 * The delete confirmation, naming the fact it is about.
 *
 * Deletion is explicit and confirmed rather than a bare delete, and the
 * panel says plainly what is lost: the fact stops grounding answers on
 * applications, and the removal cannot be undone. The choice is carried
 * by the buttons' text, not by colour alone, so it reads the same for
 * someone who cannot see the danger styling.
 */
function DeleteFactPanel({ fact, onClose }: { fact: CareerFact; onClose: () => void }) {
  const client = useQueryClient();
  const remove = useMutation({
    mutationFn: () => api.deleteCareerFact(fact.id),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["profile"] });
      void client.invalidateQueries({ queryKey: ["career-facts"] });
      onClose();
    },
  });

  return (
    <div className="mt-3 rounded-md border border-border-subtle p-3">
      <p className="text-sm font-semibold">{`Delete “${fact.title}”?`}</p>
      <p className="mt-1 text-sm text-secondary">
        This removes the fact from your profile, and it can no longer ground answers on
        applications. This cannot be undone.
      </p>
      <div className="mt-3 flex gap-2">
        <button
          type="button"
          onClick={() => remove.mutate()}
          disabled={remove.isPending}
          className="rounded-md border border-status-danger px-2 py-1 text-sm font-medium text-status-danger hover:bg-surface-hover disabled:opacity-50"
        >
          Delete fact
        </button>
        <button
          type="button"
          onClick={onClose}
          className="rounded-md border border-border px-2 py-1 text-sm font-medium hover:bg-surface-hover"
        >
          Keep fact
        </button>
      </div>
      {remove.isPending ? (
        <p role="status" className="mt-2 text-sm text-secondary">
          Deleting…
        </p>
      ) : null}
      {remove.error ? (
        <div className="mt-3">
          <ErrorState error={remove.error} />
        </div>
      ) : null}
    </div>
  );
}

/** The passages a fact is grounded in, in the words the CV used them. */
function EvidenceList({ spans }: { spans: CareerFact["evidence"] }) {
  return (
    <ul className="mt-1 space-y-1 text-sm text-secondary">
      {spans.map((span) => (
        <li key={`${span.source_id}-${span.start}`}>
          {span.section ? `${span.section}: ` : ""}
          &ldquo;{span.excerpt}&rdquo;
        </li>
      ))}
    </ul>
  );
}

/** A fact with nothing to check it against; shown in the read view and the editor. */
function NoPassageAttached() {
  return (
    <p className="mt-2 text-sm text-status-uncertain">
      This fact has no passage attached, so it cannot be checked against your CV.
    </p>
  );
}

function LabelledField({
  id,
  label,
  className,
  children,
}: {
  id: string;
  label: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div className={className}>
      <label htmlFor={id} className="mb-1 block text-sm font-medium">
        {label}
      </label>
      {children}
    </div>
  );
}

function Field({ term, children }: { term: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs font-medium text-secondary">{term}</dt>
      <dd className="text-sm">{children}</dd>
    </div>
  );
}
