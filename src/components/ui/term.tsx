"use client";
import * as T from "@radix-ui/react-tooltip";
import { useState, type ReactNode } from "react";

/** 용어 도움말(pen.dev 디자인). 네 용어의 설명은 디자인 시트 그대로다. */
export const glossary = {
  무결성: "원본과 파일이 같은지 해시로 확인합니다. 코드의 안전성을 보증하지 않습니다.",
  계보: "이 모듈이 어떤 원본에서 파생됐는지, 어떤 모듈이 가져갔는지의 관계입니다.",
  "상관 위험": "개별 탐지를 데이터 흐름·의존 근거로 이어 붙인 정적 추론 경로입니다.",
  "데이터 흐름": "변수·리소스 사이에 값이 전달되는 관계를 정적으로 분석한 것으로, 실제 실행을 관측한 것이 아닙니다.",
} as const;

/** 호버·포커스로 열리고, 터치에서는 탭으로 열고 닫는다. 이름(텍스트)은 바꾸지 않는다. */
export function Term({ k, children }: { k: keyof typeof glossary; children?: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <T.Provider delayDuration={150}>
      <T.Root open={open} onOpenChange={setOpen}>
        <T.Trigger asChild>
          <span
            tabIndex={0}
            onClick={() => setOpen((o) => !o)}
            onKeyDown={(e) => e.key === "Escape" && setOpen(false)}
            className="cursor-help underline decoration-dotted decoration-ink-3 underline-offset-4"
          >
            {children ?? k}
          </span>
        </T.Trigger>
        <T.Portal>
          <T.Content sideOffset={6} className="z-50 max-w-64 rounded-r6 bg-navy px-3 py-2 text-12 leading-relaxed text-white shadow-md">
            <strong className="mb-1 block text-13">{k}</strong>
            {glossary[k]}
            <T.Arrow className="fill-navy" />
          </T.Content>
        </T.Portal>
      </T.Root>
    </T.Provider>
  );
}
