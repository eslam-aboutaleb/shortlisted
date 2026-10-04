/**
 * Select contract (plan F1, Task 3).
 *
 * A select must be fully keyboard
 * operable: the trigger opens with
 * Enter or an arrow key, the arrow
 * keys move through the options, and
 * Enter selects. jsdom implements
 * neither `scrollIntoView` nor
 * `PointerEvent`; Radix guards both,
 * so the interaction still works.
 */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderedClassViolations } from "./token-classes";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "./select";

// jsdom implements neither pointer capture
// nor `scrollIntoView`; Radix Select's
// trigger calls `hasPointerCapture` on
// every pointer interaction and its
// content scrolls the highlighted item
// into view on open, so the missing
// methods are stubbed before the suite
// runs.
if (
  typeof Element.prototype.hasPointerCapture !==
  "function"
) {
  Element.prototype.hasPointerCapture =
    () => false;
  Element.prototype.setPointerCapture = () => {};
  Element.prototype.releasePointerCapture =
    () => {};
}
if (
  typeof Element.prototype.scrollIntoView !==
  "function"
) {
  Element.prototype.scrollIntoView = () => {};
}

function SelectFixture({
  onValueChange,
  disabled = false,
}: {
  onValueChange?: (value: string) => void;
  disabled?: boolean;
}) {
  return (
    <Select
      onValueChange={onValueChange}
      disabled={disabled}
    >
      <SelectTrigger aria-label="Role">
        <SelectValue placeholder="Choose a role" />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="engineer">Engineer</SelectItem>
        <SelectItem value="designer">Designer</SelectItem>
      </SelectContent>
    </Select>
  );
}

describe("Select", () => {
  it("renders a trigger with the placeholder", () => {
    render(<SelectFixture />);
    expect(
      screen.getByRole("combobox", { name: "Role" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Choose a role"),
    ).toBeInTheDocument();
  });

  it("opens on click and selects an item", async () => {
    const onValueChange = vi.fn();
    render(<SelectFixture onValueChange={onValueChange} />);
    await userEvent.click(
      screen.getByRole("combobox"),
    );
    expect(
      await screen.findByRole("option", {
        name: "Engineer",
      }),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("option", { name: "Designer" }),
    );
    expect(onValueChange).toHaveBeenCalledWith(
      "designer",
    );
  });

  it("opens with the keyboard and selects with Enter", async () => {
    const onValueChange = vi.fn();
    render(<SelectFixture onValueChange={onValueChange} />);
    const trigger = screen.getByRole("combobox");
    trigger.focus();
    // An arrow key opens the list and
    // highlights the first option.
    await userEvent.keyboard("{ArrowDown}");
    expect(
      await screen.findByRole("option", {
        name: "Engineer",
      }),
    ).toBeInTheDocument();
    await userEvent.keyboard("{Enter}");
    expect(onValueChange).toHaveBeenCalledWith(
      "engineer",
    );
  });

  it("moves the highlight with the arrow keys", async () => {
    const onValueChange = vi.fn();
    render(<SelectFixture onValueChange={onValueChange} />);
    const trigger = screen.getByRole("combobox");
    trigger.focus();
    await userEvent.keyboard("{ArrowDown}");
    await screen.findByRole("option", {
      name: "Engineer",
    });
    // The first option is highlighted on
    // open; the down arrow moves to the
    // second.
    await userEvent.keyboard("{ArrowDown}");
    expect(
      screen.getByRole("option", { name: "Designer" }),
    ).toHaveAttribute("data-highlighted");
    await userEvent.keyboard("{Enter}");
    expect(onValueChange).toHaveBeenCalledWith(
      "designer",
    );
  });

  it("is disabled", async () => {
    const onValueChange = vi.fn();
    render(
      <SelectFixture
        onValueChange={onValueChange}
        disabled
      />,
    );
    const trigger = screen.getByRole("combobox");
    expect(trigger).toBeDisabled();
    await userEvent.click(trigger);
    expect(onValueChange).not.toHaveBeenCalled();
  });

  it("renders the trigger and options as token classes", async () => {
    render(<SelectFixture />);
    const trigger = screen.getByRole("combobox");
    expect(renderedClassViolations(trigger.className)).toEqual(
      [],
    );
    await userEvent.click(trigger);
    const content = await screen.findByRole("listbox");
    expect(renderedClassViolations(content.className)).toEqual(
      [],
    );
    for (const option of screen.getAllByRole("option")) {
      expect(
        renderedClassViolations(option.className),
      ).toEqual([]);
    }
  });
});
