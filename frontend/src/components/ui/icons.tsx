/**
 * Inline SVG icons for the UI primitives.
 *
 * The shadcn registry imports these four
 * glyphs from `lucide-react`. This project
 * keeps the dependency footprint at zero
 * (§37: do not over-design), so the icons
 * are inline SVG using lucide's own path
 * data and 24x24 stroke geometry. They
 * inherit the current text colour, so they
 * follow the tokens like any other text.
 */

import type { SVGProps } from "react";

function Icon({
  children,
  ...props
}: SVGProps<SVGSVGElement>) {
  return (
    <svg
      aria-hidden="true"
      fill="none"
      height={24}
      width={24}
      viewBox="0 0 24 24"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      {...props}
    >
      {children}
    </svg>
  );
}

export function Check(props: SVGProps<SVGSVGElement>) {
  return (
    <Icon {...props}>
      <path d="M20 6 9 17l-5-5" />
    </Icon>
  );
}

export function ChevronDown(
  props: SVGProps<SVGSVGElement>,
) {
  return (
    <Icon {...props}>
      <path d="m6 9 6 6 6-6" />
    </Icon>
  );
}

export function ChevronUp(
  props: SVGProps<SVGSVGElement>,
) {
  return (
    <Icon {...props}>
      <path d="m18 15-6-6-6 6" />
    </Icon>
  );
}

export function Circle(
  props: SVGProps<SVGSVGElement>,
) {
  return (
    <Icon {...props}>
      <circle cx={12} cy={12} r={10} />
    </Icon>
  );
}

export function X(props: SVGProps<SVGSVGElement>) {
  return (
    <Icon {...props}>
      <path d="M18 6 6 18" />
      <path d="m6 6 12 12" />
    </Icon>
  );
}
