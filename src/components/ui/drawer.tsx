"use client";
import * as D from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type { ReactNode } from "react";
/** pen.dev Drawer: 오른쪽에서 열리는 Radix Dialog. */
export function Drawer({ open, onOpenChange, title, desc, children }: { open: boolean; onOpenChange: (o: boolean) => void; title: string; desc?: string; children: ReactNode }) {
  return (
    <D.Root open={open} onOpenChange={onOpenChange}>
      <D.Portal>
        <D.Overlay className="fixed inset-0 z-50 bg-navy/35" />
        <D.Content className="fixed inset-y-0 right-0 z-50 flex w-full max-w-[480px] flex-col overflow-y-auto border-l border-line bg-surface p-6 shadow-xl">
          <header className="mb-4 flex items-start justify-between gap-3">
            <div>
              <D.Title className="text-20 font-semibold text-ink">{title}</D.Title>
              <D.Description className={desc ? "mt-1 text-13 text-ink-3" : "sr-only"}>{desc || title}</D.Description>
            </div>
            <D.Close aria-label="닫기" className="rounded-r6 p-1 text-ink-3 hover:bg-canvas"><X size={20} /></D.Close>
          </header>
          {children}
        </D.Content>
      </D.Portal>
    </D.Root>
  );
}
