/**
 * Card contract (plan F1, Task 3).
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { renderedClassViolations } from "./token-classes";

import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "./card";

describe("Card", () => {
  it("renders its sections", () => {
    render(
      <Card>
        <CardHeader>
          <CardTitle>Job agent</CardTitle>
          <CardDescription>
            Searching for roles
          </CardDescription>
        </CardHeader>
        <CardContent>
          <p>Three applications sent.</p>
        </CardContent>
        <CardFooter>
          <p>Updated today</p>
        </CardFooter>
      </Card>,
    );
    expect(
      screen.getByText("Job agent"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Searching for roles"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Three applications sent."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Updated today"),
    ).toBeInTheDocument();
  });

  it("renders every section as token classes", () => {
    render(
      <Card data-testid="card">
        <CardHeader data-testid="header">
          <CardTitle>Job agent</CardTitle>
          <CardDescription>Searching</CardDescription>
        </CardHeader>
        <CardContent data-testid="content">
          <p>Body</p>
        </CardContent>
        <CardFooter data-testid="footer">
          <p>Footer</p>
        </CardFooter>
      </Card>,
    );
    for (const id of [
      "card",
      "header",
      "content",
      "footer",
    ]) {
      const element = screen.getByTestId(id);
      expect(
        renderedClassViolations(element.className),
        id,
      ).toEqual([]);
    }
    // The title and description carry the text
    // tokens, so they are checked too.
    expect(
      renderedClassViolations(
        screen.getByText("Job agent").className,
      ),
    ).toEqual([]);
    expect(
      renderedClassViolations(
        screen.getByText("Searching").className,
      ),
    ).toEqual([]);
  });
});
