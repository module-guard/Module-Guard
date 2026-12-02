import type { ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Info, OctagonAlert } from "lucide-react";
import { cn } from "@/lib/utils";
const tones = {
  info: { box: "bg-sev-low-bg text-sev-low-fg", Icon: Info },
  warning: { box: "bg-sev-medium-bg text-sev-medium-fg", Icon: AlertTriangle },
  danger: { box: "bg-sev-critical-bg text-sev-critical-fg", Icon: OctagonAlert },
  ok: { box: "bg-ok-bg text-ok-fg", Icon: CheckCircle2 },
} as const;
/** pen.dev Alert/{info,warning,danger,ok}. 오류는 role=alert, 나머지는 status. */
export function Alert({ tone = "info", title, children, action, className }: { tone?: keyof typeof tones; title?: ReactNode; children?: ReactNode; action?: ReactNode; className?: string }) {
  const { box, Icon } = tones[tone];
  return (
    <div role={tone === "danger" ? "alert" : "status"} className={cn("flex items-start gap-3 rounded-r10 px-4 py-3", box, className)}>
      <Icon size={20} aria-hidden className="mt-0.5" />
      <div className="min-w-0 flex-1">
        {title && <p className="text-14 font-semibold">{title}</p>}
        {children && <div className="text-13">{children}</div>}
      </div>
      {action}
    </div>
  );
}
