import type { PluginServerContext, PluginSettingsState } from "@getpaseo/plugin/server";
import { describe, expect, it, vi } from "vitest";
import contribute from "../../index.server";
import { OBSERVER_DEFAULTS, type observerSettingsSchema } from "../../shared/settings";

describe("index.server contribute lifecycle", () => {
  it("invokes settings unsubscribe cleanup on dispose", async () => {
    const unsubscribe = vi.fn();
    let listener: ((state: PluginSettingsState<typeof observerSettingsSchema>) => void) | undefined;
    const server = {
      registerSettings: vi.fn(() => ({
        subscribe: vi.fn((cb: (state: PluginSettingsState<typeof observerSettingsSchema>) => void) => {
          listener = cb;
          return unsubscribe;
        }),
        read: vi.fn(async () => ({ status: "ready" as const, values: { ...OBSERVER_DEFAULTS } })),
      })),
      handle: vi.fn(),
    } as unknown as PluginServerContext;

    const dispose = contribute(server);
    expect(listener).toBeTypeOf("function");
    expect(unsubscribe).not.toHaveBeenCalled();

    await dispose();
    expect(unsubscribe).toHaveBeenCalledTimes(1);
  });
});
