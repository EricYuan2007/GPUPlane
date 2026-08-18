import { Badge } from "./ui";

type Variant = "success" | "warning" | "danger" | "info" | "neutral";

/** status/severity string -> semantic color variant */
const MAP: Record<string, Variant> = {
  CREATED: "neutral",
  QUEUED: "neutral",
  DISPATCHING: "info",
  RUNNING: "success",
  SUCCEEDED: "success",
  FAILED: "danger",
  CANCELLED: "warning",
  LOST: "danger",
  IMPORTED: "info",
  ONLINE: "success",
  OFFLINE: "neutral",
  UNHEALTHY: "warning",
  info: "info",
  warning: "warning",
  critical: "danger",
};

export function StatusBadge({ status, pulse }: { status: string; pulse?: boolean }) {
  return (
    <Badge variant={MAP[status] ?? "neutral"} pulse={pulse || status === "RUNNING"}>
      {status}
    </Badge>
  );
}
