import { cn } from "@/lib/utils";
/** pen.dev Stepper: 번호 원 + 이름 + 한 줄 설명. 현재·완료·남은 단계를 글자와 모양으로 구분한다. */
export function Stepper({ steps, current }: { steps: { title: string; desc: string }[]; current: number }) {
  return (
    <ol aria-label="진행 단계" className="flex items-start gap-3">
      {steps.map((s, i) => {
        const n = i + 1;
        const state = n < current ? "done" : n === current ? "current" : "todo";
        return (
          <li key={s.title} aria-current={state === "current" ? "step" : undefined} className={cn("flex min-w-0 items-start gap-3", i < steps.length - 1 && "flex-1")}>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <span className={cn("flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-12 font-semibold", state === "todo" ? "border-line-strong text-ink-3" : "border-brand bg-brand-soft text-brand-text")}>
                  {state === "done" ? "✓" : n}
                </span>
                <span className={cn("whitespace-nowrap text-14", state === "current" ? "font-semibold text-ink" : "text-ink-2")}>{s.title}</span>
              </div>
              <p className="mt-1 hidden text-13 text-ink-3 sm:block">{s.desc}</p>
            </div>
            {i < steps.length - 1 && <span aria-hidden className="mt-3 hidden h-px flex-1 bg-line sm:block" />}
          </li>
        );
      })}
    </ol>
  );
}
