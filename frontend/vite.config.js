import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import path from "node:path";
/**
 * The SPA and the API are different origins in development (5173 vs the API
 * port), and the client calls same-origin `/api/...`. Without this proxy every
 * request 404s against Vite - including the SSE stream, which then shows the
 * agent as permanently reconnecting.
 */
const API_PORT = process.env.APP_API_PORT ?? "8010";
const API_ORIGIN = process.env.APP_API_ORIGIN ?? `http://127.0.0.1:${API_PORT}`;
export default defineConfig({
    plugins: [react(), tailwindcss()],
    resolve: {
        alias: {
            "@": path.resolve(import.meta.dirname, "./src"),
        },
    },
    server: {
        port: 5173,
        strictPort: true,
        host: "127.0.0.1",
        proxy: {
            "/api": {
                target: API_ORIGIN,
                changeOrigin: false,
                // SSE must not be buffered or the browser receives the whole stream at
                // disconnect instead of frame by frame.
                configure: (proxy) => {
                    proxy.on("proxyRes", (proxyRes) => {
                        if (proxyRes.headers["content-type"]?.includes("text/event-stream")) {
                            proxyRes.headers["cache-control"] = "no-cache, no-transform";
                        }
                    });
                },
            },
        },
    },
    build: {
        outDir: "dist",
        sourcemap: true,
    },
    test: {
        environment: "jsdom",
        globals: true,
        setupFiles: ["./tests/setup.ts"],
        include: ["src/**/*.test.{ts,tsx}"],
        css: true,
    },
});
