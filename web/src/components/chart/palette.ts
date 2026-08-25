/**
 * Categorical run colors, stable across pages: the same run id always maps to
 * the same color on Experiments / Compare / Dashboard / RunDetail.
 *
 * Palette is tuned for the dark surface #11161f (keep hue separation high —
 * greens/blues/yellows first, they read best on dark).
 */

export const RUN_PALETTE = [
  "#4cc38a", // green (accent)
  "#5ea6ff", // blue
  "#f2cc60", // yellow
  "#ff7a90", // pink-red
  "#b58cff", // purple
  "#5ed4d4", // cyan
  "#ffa561", // orange
  "#8fd460", // lime
  "#d4a5ff", // lavender
  "#ff9f7a", // salmon
] as const;

/** djb2 string hash → deterministic palette entry. */
export function colorOf(id: string): string {
  let h = 5381;
  for (let i = 0; i < id.length; i++) h = ((h << 5) + h + id.charCodeAt(i)) | 0;
  return RUN_PALETTE[Math.abs(h) % RUN_PALETTE.length];
}
