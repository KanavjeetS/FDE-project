// Readable text for values the API sends as JSON objects (features, evidence, contributions).
// Objects become "key: value" pairs, arrays become comma lists. Nothing is hidden: every key shows.

export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "not set";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) return value.map((item: unknown) => formatValue(item)).join(", ");
  if (typeof value === "object") {
    return Object.entries(value as Record<string, unknown>)
      .map(([key, item]) => `${key}: ${formatValue(item)}`)
      .join("; ");
  }
  if (typeof value === "bigint") return value.toString();
  return "unsupported value";
}

export function labelFor(key: string): string {
  const spaced = key.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}
