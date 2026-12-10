import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev: Vite on MIGRATEOS_WEB_PORT (default 5180) proxies /api to Django (MIGRATEOS_API_PORT, default 8765).
// strictPort: fail loudly instead of drifting onto a port another app expects. Build: Django serves web/dist.
const apiPort = process.env.MIGRATEOS_API_PORT ?? "8765";
const webPort = Number(process.env.MIGRATEOS_WEB_PORT ?? "5180");

export default defineConfig({
  plugins: [react()],
  server: { port: webPort, strictPort: true, proxy: { "/api": `http://127.0.0.1:${apiPort}` } },
});
