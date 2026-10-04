/**
 * Dialog contract (plan F1, Task 3).
 *
 * A dialog must open from its trigger,
 * be labelled by its title, trap focus
 * inside, and close on Escape.
 *
 * jsdom implements neither
 * `scrollIntoView` nor pointer capture;
 * Radix's focus management and the
 * dismissable layer call both, so the
 * missing methods are stubbed before
 * the suite runs.
 */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderedClassViolations } from "./token-classes";

import { Button } from "./button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "./dialog";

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

function DialogFixture({
  onConfirm,
}: {
  onConfirm?: () => void;
}) {
  return (
    <Dialog>
      <DialogTrigger>Delete</DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>
            Confirm delete
          </DialogTitle>
          <DialogDescription>
            This cannot be undone.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline">
            Cancel
          </Button>
          <Button
            variant="destructive"
            onClick={onConfirm}
          >
            Confirm
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

describe("Dialog", () => {
  it("renders its trigger", () => {
    render(<DialogFixture />);
    expect(
      screen.getByRole("button", {
        name: "Delete",
      }),
    ).toBeInTheDocument();
  });

  it("opens on trigger click", async () => {
    render(<DialogFixture />);
    await userEvent.click(
      screen.getByRole("button", {
        name: "Delete",
      }),
    );
    expect(
      await screen.findByRole("dialog"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Confirm delete"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("This cannot be undone."),
    ).toBeInTheDocument();
  });

  it("is labelled by its title", async () => {
    render(<DialogFixture />);
    await userEvent.click(
      screen.getByRole("button", {
        name: "Delete",
      }),
    );
    const dialog = await screen.findByRole(
      "dialog",
    );
    // The dialog is labelled by its
    // title, not by a div around it.
    expect(dialog).toHaveAttribute(
      "aria-labelledby",
    );
    const labelId = dialog.getAttribute(
      "aria-labelledby",
    );
    expect(labelId).toBeTruthy();
    expect(
      document.getElementById(labelId!),
    ).toHaveTextContent("Confirm delete");
    expect(dialog).toHaveAccessibleName(
      "Confirm delete",
    );
  });

  it("closes on Escape", async () => {
    render(<DialogFixture />);
    await userEvent.click(
      screen.getByRole("button", {
        name: "Delete",
      }),
    );
    expect(
      await screen.findByRole("dialog"),
    ).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(
      screen.queryByRole("dialog"),
    ).not.toBeInTheDocument();
  });

  it("traps focus inside, wrapping Tab", async () => {
    render(<DialogFixture />);
    await userEvent.click(
      screen.getByRole("button", {
        name: "Delete",
      }),
    );
    const dialog = await screen.findByRole(
      "dialog",
    );
    // Focus starts inside the dialog.
    expect(
      dialog.contains(document.activeElement),
    ).toBe(true);
    // The focusable elements, in DOM
    // order, are Cancel, Confirm and
    // the close control.
    const confirmButton = screen.getByRole(
      "button",
      { name: "Confirm" },
    );
    confirmButton.focus();
    await userEvent.tab();
    expect(document.activeElement).toBe(
      screen.getByRole("button", {
        name: "Close",
      }),
    );
    // Tab from the last element wraps
    // to the first.
    await userEvent.tab();
    expect(document.activeElement).toBe(
      screen.getByRole("button", {
        name: "Cancel",
      }),
    );
  });

  it("runs the actions inside it", async () => {
    const onConfirm = vi.fn();
    render(<DialogFixture onConfirm={onConfirm} />);
    await userEvent.click(
      screen.getByRole("button", {
        name: "Delete",
      }),
    );
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Confirm",
      }),
    );
    expect(onConfirm).toHaveBeenCalledOnce();
  });

  it("renders the trigger and content as token classes", async () => {
    render(<DialogFixture />);
    const trigger = screen.getByRole("button", {
      name: "Delete",
    });
    expect(
      renderedClassViolations(trigger.className),
    ).toEqual([]);
    await userEvent.click(trigger);
    const dialog = await screen.findByRole(
      "dialog",
    );
    expect(
      renderedClassViolations(dialog.className),
    ).toEqual([]);
  });
});
