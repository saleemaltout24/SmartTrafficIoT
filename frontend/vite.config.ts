import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

const local = (path: string) => fileURLToPath(new URL(path, import.meta.url));
export default defineConfig(({ mode }) => ({
  resolve: {
    alias: {
      "@analytics": local(process.env.VITEST && mode === "wp04"
        ? "./shared/AnalyticsStub.tsx" : "./src/analytics/Analytics.tsx"),
    },
  },
  test: {
    environment: "node",
  },
}));
