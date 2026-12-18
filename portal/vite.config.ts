import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Прокси на локально запущенные сервисы (python manage.py dev),
// nginx локально НЕ нужен (BASELINE §12/§20).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api/v1/auth": { target: "http://127.0.0.1:8000", changeOrigin: false },
      "/api/v1/orgs": { target: "http://127.0.0.1:8000", changeOrigin: false },
      "/api/v1/users": { target: "http://127.0.0.1:8000", changeOrigin: false },
      "/api/v1/stations": { target: "http://127.0.0.1:8001", changeOrigin: false },
      "/api/v1/telemetry": { target: "http://127.0.0.1:8002", changeOrigin: false },
      "/api/v1/data": { target: "http://127.0.0.1:8002", changeOrigin: false },
      "/api/v1/operator": { target: "http://127.0.0.1:8002", changeOrigin: false },
      "/api/v1/ingest": { target: "http://127.0.0.1:8002", changeOrigin: false },
      "/docs": { target: "http://127.0.0.1:8000", changeOrigin: false },
      "/openapi.json": { target: "http://127.0.0.1:8000", changeOrigin: false },
      "/api/v1/reports": { target: "http://127.0.0.1:8003", changeOrigin: false },
    },
  },
});
