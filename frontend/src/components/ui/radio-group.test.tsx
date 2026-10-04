/**
 * RadioGroup contract (plan F1, Task 3).
 *
 * A radio group is a single-selection
 * list: clicking an item selects it,
 * and the arrow keys move the selection
 * (selecting as they go), which is the
 * keyboard contract a screen reader
 * expects.
 */

import {
  act,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderedClassViolations } from "./token-classes";

import { Label } from "./label";
import {
  RadioGroup,
  RadioGroupItem,
} from "./radio-group";

/** The roving-focus group moves focus in a
 *  `setTimeout`, and `userEvent` with the
 *  default zero delay does not flush
 *  macrotasks. Flushing inside `act`
 *  settles the focus move — and the
 *  selection it triggers — before the
 *  assertions run.
 *
 *  Arrow keys are dispatched with
 *  `fireEvent.keyDown` (keydown only):
 *  the item marks an arrow key as
 *  pressed on keydown and clears it on
 *  keyup, and the focus move happens
 *  between the two in a real browser.
 *  `userEvent.keyboard` dispatches both
 *  at once, which would clear the flag
 *  before the focus move runs. */
async function pressArrowKey(
  element: Element,
  key: string,
) {
  fireEvent.keyDown(element, { key });
  await flushFocusMove();
}

async function flushFocusMove() {
  await act(async () => {
    await new Promise((resolve) => {
      setTimeout(resolve, 0);
    });
  });
}

function RadioGroupFixture({
  value,
  onValueChange,
}: {
  value?: string;
  onValueChange?: (value: string) => void;
}) {
  return (
    <RadioGroup value={value} onValueChange={onValueChange}>
      <div className="flex items-center space-x-2">
        <RadioGroupItem value="remote" id="remote" />
        <Label htmlFor="remote">Remote</Label>
      </div>
      <div className="flex items-center space-x-2">
        <RadioGroupItem value="hybrid" id="hybrid" />
        <Label htmlFor="hybrid">Hybrid</Label>
      </div>
      <div className="flex items-center space-x-2">
        <RadioGroupItem
          value="onsite"
          id="onsite"
          disabled
        />
        <Label htmlFor="onsite">On-site</Label>
      </div>
    </RadioGroup>
  );
}

describe("RadioGroup", () => {
  it("renders as a radio group with options", () => {
    render(<RadioGroupFixture />);
    expect(
      screen.getByRole("radiogroup"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("radio", { name: "Remote" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("radio", { name: "Hybrid" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("radio", { name: "On-site" }),
    ).toBeInTheDocument();
  });

  it("selects an item when clicked", async () => {
    const onValueChange = vi.fn();
    render(
      <RadioGroupFixture onValueChange={onValueChange} />,
    );
    await userEvent.click(
      screen.getByRole("radio", { name: "Hybrid" }),
    );
    expect(onValueChange).toHaveBeenCalledWith("hybrid");
    expect(
      screen.getByRole("radio", { name: "Hybrid" }),
    ).toBeChecked();
  });

  it("moves the selection with the arrow keys", async () => {
    const onValueChange = vi.fn();
    render(
      <RadioGroupFixture onValueChange={onValueChange} />,
    );
    const remote = screen.getByRole("radio", {
      name: "Remote",
    });
    remote.focus();
    // The down arrow selects the next item.
    await pressArrowKey(remote, "ArrowDown");
    expect(onValueChange).toHaveBeenCalledWith("hybrid");
    expect(
      screen.getByRole("radio", { name: "Hybrid" }),
    ).toHaveFocus();
    // The up arrow wraps back to the first.
    const hybrid = screen.getByRole("radio", {
      name: "Hybrid",
    });
    await pressArrowKey(hybrid, "ArrowUp");
    expect(onValueChange).toHaveBeenCalledWith("remote");
  });

  it("skips a disabled item", async () => {
    const onValueChange = vi.fn();
    render(
      <RadioGroupFixture onValueChange={onValueChange} />,
    );
    const hybrid = screen.getByRole("radio", {
      name: "Hybrid",
    });
    hybrid.focus();
    // On-site is disabled, so the down arrow
    // wraps to the first item instead.
    await pressArrowKey(hybrid, "ArrowDown");
    expect(onValueChange).toHaveBeenCalledWith("remote");
  });

  it("renders a controlled value", () => {
    render(<RadioGroupFixture value="hybrid" />);
    expect(
      screen.getByRole("radio", { name: "Hybrid" }),
    ).toBeChecked();
    expect(
      screen.getByRole("radio", { name: "Remote" }),
    ).not.toBeChecked();
  });

  it("renders only token classes", () => {
    render(<RadioGroupFixture />);
    for (const radio of screen.getAllByRole("radio")) {
      expect(
        renderedClassViolations(radio.className),
      ).toEqual([]);
    }
  });
});
