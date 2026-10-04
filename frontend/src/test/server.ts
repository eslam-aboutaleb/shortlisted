/** Node (vitest) MSW server, built from the shared handlers. */

import { setupServer } from "msw/node";

import { handlers } from "./handlers";

export const server = setupServer(...handlers);
