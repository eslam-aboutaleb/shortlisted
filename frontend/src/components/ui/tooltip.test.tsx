/**
 * Tooltip contract (plan F1, Task 3).
 *
 * A tooltip appears on hover and on
 * focus, carries the `tooltip` role,
 * and disappears when the trigger is
 * left. The provider's `delayDuration`
 * is zero so the test does not wait
 * out the real hover delay.
 */

import {
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { renderedClassViolations } from "./token-classes";

import { Button } from "./button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "./tooltip";

function TooltipFixture({
  label = "Saved",
}: {
  label?: string;
}) {
  return (
    <TooltipProvider delayDuration={0}>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button variant="outline">
            Hover me
          </Button>
        </TooltipTrigger>
        <TooltipContent>{label}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}

describe("Tooltip", () => {
  it("renders its trigger", () => {
    render(<TooltipFixture />);
    expect(
      screen.getByRole("button", {
        name: "Hover me",
      }),
    ).toBeInTheDocument();
  });

  it("appears on hover with the tooltip role", async () => {
    render(<TooltipFixture label="Saved" />);
    await userEvent.hover(
      screen.getByRole("button", {
        name: "Hover me",
      }),
    );
    const tooltip = await screen.findByRole(
      "tooltip",
    );
    expect(tooltip).toHaveTextContent("Saved");
  });

  it("appears on focus", async () => {
    render(<TooltipFixture label="Saved" />);
    const trigger = screen.getByRole("button", {
      name: "Hover me",
    });
    trigger.focus();
    const tooltip = await screen.findByRole(
      "tooltip",
    );
    expect(tooltip).toHaveTextContent("Saved");
  });

  it("disappears when the trigger is left", async () => {
    render(<TooltipFixture label="Saved" />);
    const trigger = screen.getByRole("button", {
      name: "Hover me",
    });
    await userEvent.hover(trigger);
    expect(
      await screen.findByRole("tooltip"),
    ).toBeInTheDocument();
    await userEvent.unhover(trigger);
    // The content is hoverable, so leaving
    // the trigger alone keeps the tooltip
    // open while the pointer may be moving
    // towards it. It closes once the
    // pointer leaves the grace area
    // between the trigger and the content.
    fireEvent.pointerMove(document.body, {
      clientX: 100,
      clientY: 100,
    });
    await waitFor(() => {
      expect(
        screen.queryByRole("tooltip"),
      ).not.toBeInTheDocument();
    });
  });

  it("renders the trigger and content as token classes", async () => {
    render(<TooltipFixture />);
    const trigger = screen.getByRole("button", {
      name: "Hover me",
    });
    expect(
      renderedClassViolations(trigger.className),
    ).toEqual([]);
    await userEvent.hover(trigger);
    const tooltip = await screen.findByRole(
      "tooltip",
    );
    expect(
      renderedClassViolations(tooltip.className),
    ).toEqual([]);
  });
});
