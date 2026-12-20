// Risk, severity and status are always shown as text. The colour is a second cue, never the only one.

export type Tone = "neutral" | "info" | "success" | "warning" | "danger";

interface StatusBadgeProps {
  label: string;
  tone?: Tone;
  testId?: string;
}

export function StatusBadge({ label, tone = "neutral", testId }: StatusBadgeProps) {
  return (
    <span className={`badge badge-${tone}`} data-testid={testId ?? "status-badge"}>
      {label}
    </span>
  );
}

export function severityTone(severity: string): Tone {
  switch (severity.toUpperCase()) {
    case "CRITICAL":
    case "HIGH":
      return "danger";
    case "MEDIUM":
      return "warning";
    case "LOW":
      return "info";
    default:
      return "neutral";
  }
}

export function bandTone(band: string | null): Tone {
  switch ((band ?? "").toUpperCase()) {
    case "RED":
    case "HIGH":
      return "danger";
    case "AMBER":
    case "MEDIUM":
      return "warning";
    case "GREEN":
    case "LOW":
      return "success";
    default:
      return "neutral";
  }
}
