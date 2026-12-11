import path from "node:path";
import { defineConfig } from "vitest/config";

// The one thing vitest needs that Next provides for free: the `@/` alias
// from tsconfig.json. Without this, any component test importing a component
// that itself imports `@/lib/...` fails to resolve — which is every panel.
export default defineConfig({
  // Next compiles JSX with the automatic runtime (no `React` import
  // needed); vitest's esbuild default is the classic runtime, which fails
  // any component that uses JSX without importing React — which is most of
  // the app. Match Next so component tests exercise the same code.
  esbuild: { jsx: "automatic" },
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "src"),
    },
  },
});
