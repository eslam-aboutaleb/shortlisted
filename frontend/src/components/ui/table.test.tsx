/**
 * Table contract (plan F1, Task 3).
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { renderedClassViolations } from "./token-classes";

import {
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "./table";

describe("Table", () => {
  it("renders a labelled table with rows and cells", () => {
    render(
      <Table>
        <TableCaption>Recent jobs</TableCaption>
        <TableHeader>
          <TableRow>
            <TableHead>Title</TableHead>
            <TableHead>Company</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          <TableRow>
            <TableCell>Engineer</TableCell>
            <TableCell>Acme</TableCell>
          </TableRow>
        </TableBody>
      </Table>,
    );
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(
      screen.getByRole("columnheader", { name: "Title" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("columnheader", { name: "Company" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("cell", { name: "Engineer" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("cell", { name: "Acme" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Recent jobs"),
    ).toBeInTheDocument();
  });

  it("renders every part as token classes", () => {
    render(
      <Table>
        <TableCaption>Recent jobs</TableCaption>
        <TableHeader>
          <TableRow>
            <TableHead>Title</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          <TableRow>
            <TableCell>Engineer</TableCell>
          </TableRow>
        </TableBody>
      </Table>,
    );
    const parts = [
      screen.getByRole("table"),
      screen.getByText("Recent jobs"),
      ...screen.getAllByRole("row"),
      screen.getByRole("columnheader", { name: "Title" }),
      screen.getByRole("cell", { name: "Engineer" }),
    ];
    for (const part of parts) {
      expect(
        renderedClassViolations(part.className),
      ).toEqual([]);
    }
  });
});
