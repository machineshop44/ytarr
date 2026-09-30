export const QUALITY_OPTIONS = [
  { value: "", label: "Default (Settings)" },
  { value: "best", label: "Best available" },
  { value: "2160p", label: "2160p (4K) or lower" },
  { value: "1440p", label: "1440p (2K) or lower" },
  { value: "1080p", label: "1080p or lower" },
  { value: "720p", label: "720p or lower" },
  { value: "480p", label: "480p or lower" },
  { value: "worst", label: "Worst (smallest)" },
  { value: "custom", label: "Custom format string" },
] as const;

export const DEFAULT_QUALITY_OPTIONS = [
  { value: "best", label: "Best available" },
  { value: "2160p", label: "2160p (4K) or lower" },
  { value: "1440p", label: "1440p (2K) or lower" },
  { value: "1080p", label: "1080p or lower" },
  { value: "720p", label: "720p or lower" },
  { value: "480p", label: "480p or lower" },
  { value: "worst", label: "Worst (smallest)" },
  { value: "custom", label: "Custom format string" },
] as const;

/** Per-source / Add New quality when Media type is Music. */
export const MUSIC_QUALITY_OPTIONS = [
  { value: "", label: "Default (Settings)" },
  { value: "best", label: "Lossless FLAC (best stream, no re-encode)" },
  { value: "aac", label: "AAC ~128 kbps .m4a (original, smallest)" },
  { value: "custom", label: "Custom format string" },
] as const;

/** Settings → Quality default for music downloads. */
export const DEFAULT_MUSIC_QUALITY_OPTIONS = [
  { value: "best", label: "Lossless FLAC (best stream, no re-encode)" },
  { value: "aac", label: "AAC ~128 kbps .m4a (original, smallest)" },
  { value: "custom", label: "Custom format string" },
] as const;

const LEGACY_MUSIC_QUALITY = new Set(["320k", "192k", "128k", "64k", "worst"]);

export const MEDIA_TYPE_OPTIONS = [
  { value: "video", label: "Video — library root" },
  { value: "audio", label: "Music (audio) — music library" },
] as const;

export type QualityId = (typeof QUALITY_OPTIONS)[number]["value"];
export type MusicQualityId = (typeof MUSIC_QUALITY_OPTIONS)[number]["value"];
export type MediaTypeId = (typeof MEDIA_TYPE_OPTIONS)[number]["value"];

const VIDEO_QUALITY_VALUES = new Set<string>(QUALITY_OPTIONS.map((o) => o.value));
const MUSIC_QUALITY_VALUES = new Set<string>(MUSIC_QUALITY_OPTIONS.map((o) => o.value));

export function qualityOptionsFor(mediaType: string) {
  return (mediaType || "video").trim().toLowerCase() === "audio"
    ? MUSIC_QUALITY_OPTIONS
    : QUALITY_OPTIONS;
}

/** Drop incompatible preset when switching Video ↔ Music (keep Default / best / worst / custom). */
export function coerceQualityForMedia(quality: string, mediaType: string): string {
  const q = (quality || "").trim().toLowerCase();
  if (!q) return "";
  const audio = (mediaType || "video").trim().toLowerCase() === "audio";
  const allowed = audio ? MUSIC_QUALITY_VALUES : VIDEO_QUALITY_VALUES;
  if (allowed.has(q)) return q;
  if (q === "best" || q === "custom") return q;
  if (audio && LEGACY_MUSIC_QUALITY.has(q)) return "aac";
  if (q === "worst") return q;
  return "";
}

export function qualityLabel(quality: string | undefined, mediaType?: string): string {
  let q = (quality || "").trim().toLowerCase();
  const audio = (mediaType || "video").trim().toLowerCase() === "audio";
  if (audio && q === "best") return "Lossless FLAC";
  if (!q || q === "best") return "Any";
  if (audio && LEGACY_MUSIC_QUALITY.has(q)) q = "aac";
  const opts = qualityOptionsFor(mediaType || "video");
  const hit = opts.find((o) => o.value === q);
  return hit?.label ?? q;
}
