/**
 * Button contract (plan F1, Task 3).
 *
 * Asserts the five properties every primitive must
 * have: it renders, it is keyboard-activatable,
 * focus is visible (via the global `:focus-visible`
 * outline — no component may carry its own ring),
 * the disabled state is real, and every class it
 * renders is a project token class.
 */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { renderedClassViolations } from "./token-classes";

import { Button } from "./button";

describe("Button", () => {
  it("renders its label", () => {
    render(<Button>Save</Button>);
    expect(
      screen.getByRole("button", { name: "Save" }),
    ).toBeInTheDocument();
  });

  it("fires onClick when clicked", async () => {
    const onClick = vi.fn();
    render(<Button onClick={onClick}>Save</Button>);
    await userEvent.click(screen.getByRole("button"));
    expect(onClick).toHaveBeenCalledOnce();
  });

  it("is keyboard-activatable with Enter and Space", async () => {
    const onClick = vi.fn();
    render(<Button onClick={onClick}>Save</Button>);
    const button = screen.getByRole("button");
    button.focus();
    await userEvent.keyboard("{Enter}");
    await userEvent.keyboard(" ");
    expect(onClick).toHaveBeenCalledTimes(2);
  });

  it("receives focus, with no ring of its own", () => {
    // jsdom does not apply stylesheets, so focus
    // visibility is asserted structurally: the button
    // is focusable, and it carries no `ring-*`
    // utility — the global `:focus-visible` outline
    // in `globals.css` is the single treatment.
    render(<Button>Save</Button>);
    const button = screen.getByRole("button");
    button.focus();
    expect(document.activeElement).toBe(button);
    expect(renderedClassViolations(button.className)).toEqual(
      [],
    );
  });

  it("is disabled and does not fire", async () => {
    const onClick = vi.fn();
    render(
      <Button disabled onClick={onClick}>
        Save
      </Button>,
    );
    const button = screen.getByRole("button");
    expect(button).toBeDisabled();
    await userEvent.click(button);
    expect(onClick).not.toHaveBeenCalled();
  });

  it("renders every variant and size as token classes", () => {
    for (const variant of [
      "default",
      "destructive",
      "outline",
      "secondary",
      "ghost",
      "link",
    ] as const) {
      for (const size of [
        "default",
        "sm",
        "lg",
        "icon",
      ] as const) {
        const { unmount } = render(
          <Button variant={variant} size={size}>
            Save
          </Button>,
        );
        const button = screen.getByRole("button");
        expect(
          renderedClassViolations(button.className),
          `${variant}/${size}: ${button.className}`,
        ).toEqual([]);
        unmount();
      }
    }
  });

  it("lets a caller override the variant classes", () => {
    // `cn` merges, so the caller's token class wins
    // and no shadcn semantic class can survive.
    render(<Button className="bg-canvas">Save</Button>);
    const button = screen.getByRole("button");
    const classes = button.className.split(/\s+/);
    expect(classes).toContain("bg-canvas");
    expect(classes).not.toContain("bg-accent");
    expect(renderedClassViolations(button.className)).toEqual(
      [],
    );
  });

  it("renders through a Slot when asChild is set", () => {
    render(
      <Button asChild>
        <a href="/jobs">View jobs</a>
      </Button>,
    );
    const link = screen.getByRole("link", { name: "View jobs" });
    expect(link).toBeInTheDocument();
    expect(renderedClassViolations(link.className)).toEqual([]);
  });
});
