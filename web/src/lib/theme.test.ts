import { describe, it, expect, beforeEach, vi } from "vitest";
import { get } from "svelte/store";

let prefersLight = false;
const listeners = new Set<() => void>();

function mockMatchMedia() {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: vi.fn(() => ({
      get matches() {
        return prefersLight;
      },
      addEventListener: (_: string, fn: () => void) => listeners.add(fn),
      removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
    })),
  });
}

async function load() {
  vi.resetModules();
  return import("./theme");
}

describe("theme", () => {
  beforeEach(() => {
    localStorage.clear();
    listeners.clear();
    prefersLight = false;
    mockMatchMedia();
  });

  it("defaults to system and follows the OS setting live", async () => {
    const { theme, themePreference } = await load();
    expect(get(themePreference)).toBe("system");
    const seen: string[] = [];
    const stop = theme.subscribe((t) => seen.push(t));
    prefersLight = true;
    listeners.forEach((fn) => fn());
    stop();
    expect(seen).toEqual(["dark", "light"]);
  });

  it("keeps a stored light or dark choice from earlier versions", async () => {
    localStorage.setItem("theme", "light");
    const { theme, themePreference } = await load();
    expect(get(themePreference)).toBe("light");
    expect(get(theme)).toBe("light");
  });

  it("persists explicit choices and clears storage for system", async () => {
    const { theme, themePreference } = await load();
    themePreference.set("light");
    expect(localStorage.getItem("theme")).toBe("light");
    expect(get(theme)).toBe("light");
    themePreference.set("system");
    expect(localStorage.getItem("theme")).toBeNull();
    expect(get(theme)).toBe("dark");
  });
});
