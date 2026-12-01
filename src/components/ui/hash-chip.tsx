"use client";
import { useState } from "react";
import { Check, Copy } from "lucide-react";
import { Tooltip } from "./tooltip";
/** pen.dev HashChip: 가운데 말줄임 + 복사 버튼 + 전체 값 툴팁. */
export function HashChip({ value, head = 8, tail = 8 }: { value: string; head?: number; tail?: number }) {
  const [copied, setCopied] = useState(false);
  const short = value.length > head + tail + 1 ? `${value.slice(0, head)}…${value.slice(-tail)}` : value;
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* 클립보드 권한이 없으면 값은 툴팁에서 확인한다 */
    }
  }
  return (
    <span className="inline-flex h-ctl-sm max-w-full items-center gap-2 rounded-r6 border border-line bg-canvas px-2 font-mono text-13 text-ink">
      <Tooltip content={value}><span tabIndex={0} className="truncate">{short}</span></Tooltip>
      <button type="button" onClick={() => void copy()} aria-label={copied ? "복사됨" : "값 복사"} className="text-ink-3 hover:text-navy">
        {copied ? <Check size={16} /> : <Copy size={16} />}
      </button>
    </span>
  );
}
