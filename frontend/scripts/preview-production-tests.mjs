// Test harness: serve the real dist artifact, plus legacy worker scripts solely
// to reproduce an upgrade from an older deployment on the same browser origin.
import { preview } from "vite";

await preview({
    preview: { host: "127.0.0.1", port: 15179, strictPort: true },
    plugins: [
        {
            name: "legacy-worker-upgrade-fixture",
            configurePreviewServer(server) {
                server.middlewares.use((request, response, next) => {
                    const pathname = request.url?.split("?")[0];
                    if (
                        pathname !== "/mockServiceWorker.js" &&
                        pathname !== "/unrelated/offline-worker.js"
                    ) {
                        return next();
                    }
                    response.setHeader("Content-Type", "text/javascript");
                    response.setHeader("Cache-Control", "no-store");
                    response.end(`
          self.addEventListener('install', () => self.skipWaiting());
          self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));
          ${
              pathname === "/mockServiceWorker.js"
                  ? `
          self.addEventListener('fetch', event => {
            if (new URL(event.request.url).pathname === '/api/jobs') {
              event.respondWith(Response.json({items:[{id:'legacy-fixture'}],has_more:false,next_cursor:null}));
            }
          });`
                  : ""
          }
        `);
                });
            },
        },
    ],
});
