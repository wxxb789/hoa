import { defineSettings } from "@getpaseo/plugin";
import { z } from "zod";

/** The Windows extended-path ceiling in UTF-16 code units; longer values are not usable OS paths. */
const RUN_ROOT_MAX_UNITS = 32767;

export const observerSettingsSchema = z.object({
  /**
   * Absolute path to the launcher run root. Empty resolves from `GDD_RUN_ROOT`, then the documented
   * defaults. Counted on the JS string length because zod's string `.max()` measures code points,
   * which would let a surrogate-heavy value past the UTF-16 ceiling.
   */
  runRoot: z
    .string()
    .refine((value) => value.length <= RUN_ROOT_MAX_UNITS, {
      error: `runRoot must be at most ${RUN_ROOT_MAX_UNITS} UTF-16 code units`,
    })
    .default(""),
  pollIntervalMs: z.number().int().min(500).max(60000).default(2000),
  /**
   * Activity entries a follow shows. `state.json` holds at most `ACTIVITY_LIMIT`; a larger value
   * saved by an earlier version still parses, and the server clamps every follow to that limit.
   */
  tailLines: z.number().int().min(10).max(500).default(20),
});

export const observerSettings = defineSettings({
  id: "observer",
  scope: "host",
  version: 1,
  schema: observerSettingsSchema,
});

export type ObserverSettings = z.infer<typeof observerSettingsSchema>;

export const OBSERVER_DEFAULTS: ObserverSettings = observerSettingsSchema.parse({});

/** The activity limits the settings screen offers; 50 is the most entries `state.json` holds. */
export const TAIL_OPTIONS = [10, 20, 50] as const;

/**
 * The limit a stored `tailLines` means: the smallest offered option at or above it, so a value saved
 * by an earlier version (40, 80, 500) is shown and applied as the same option.
 */
export function effectiveTail(stored: number): number {
  return TAIL_OPTIONS.find((lines) => lines >= stored) ?? TAIL_OPTIONS[TAIL_OPTIONS.length - 1];
}
