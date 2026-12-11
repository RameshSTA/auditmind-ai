/**
 * Regression: a server component must not call a function exported from a "use client" module.
 * Next.js refuses at request time ("Attempted to call X() from the server but X is on the
 * client"), so the page answers HTTP 500 even though tsc, lint and unit tests all pass. Shared
 * helpers belong in a plain module under src/lib.
 */
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, normalize, resolve } from "node:path";

import { describe, expect, it } from "vitest";

const SRC = resolve(__dirname, "..", "src");

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) return walk(full);
    return /\.tsx?$/.test(name) ? [full] : [];
  });
}

function isClientModule(path: string): boolean {
  const head = readFileSync(path, "utf8").slice(0, 400);
  return /^\s*(\/\/[^\n]*\n|\/\*[\s\S]*?\*\/\s*)*["']use client["']/.test(head);
}

function resolveImport(spec: string, from: string): string | null {
  const base = spec.startsWith("@/")
    ? join(SRC, spec.slice(2))
    : spec.startsWith(".")
      ? normalize(join(dirname(from), spec))
      : null;
  if (!base) return null;
  for (const suffix of [".tsx", ".ts", "/index.tsx", "/index.ts"]) {
    if (existsSync(base + suffix)) return base + suffix;
  }
  return null;
}

describe("server/client module boundary", () => {
  it("no server module calls a function imported from a client module", () => {
    const offenders: string[] = [];
    for (const file of walk(SRC)) {
      if (isClientModule(file)) continue;
      const source = readFileSync(file, "utf8");
      for (const match of source.matchAll(/import\s*\{([^}]*)\}\s*from\s*"([^"]+)"/g)) {
        const [, names = "", spec = ""] = match;
        const target = resolveImport(spec, file);
        if (!target || !isClientModule(target)) continue;
        for (const raw of names.split(",")) {
          const entry = raw.trim();
          if (!entry || entry.startsWith("type ")) continue;
          const local = (entry.split(" as ").pop() ?? entry).trim();
          if (/^[a-z]/.test(local) && new RegExp(`\\b${local}\\s*\\(`).test(source)) {
            offenders.push(`${file.replace(SRC, "src")} calls ${local}() from ${target.replace(SRC, "src")}`);
          }
        }
      }
    }
    expect(offenders).toEqual([]);
  });
});
