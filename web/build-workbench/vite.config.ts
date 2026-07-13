import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  base: "/build-workbench/",
  plugins: [react()],
  server: {
    proxy: {
      "/build-workbench/api": "http://127.0.0.1:8000",
      "/platform/api": "http://127.0.0.1:8000",
    },
  },
});
