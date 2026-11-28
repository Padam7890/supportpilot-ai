"use client";

import { Button } from "@/components/ui";
import { useSyncExternalStore } from "react";
import {
  readTypographyScale,
  setTypographyScale,
  TYPOGRAPHY_SCALE_CHANGE_EVENT,
  type TypographyScale,
} from "@/lib/typography-scale";
import { cn } from "@/lib/utils";

const OPTIONS: { id: TypographyScale; label: string; description: string; preview: { menu: string; body: string; title: string } }[] = [
  {
    id: "compact",
    label: "Compact",
    description: "Dense tables and power-user workflows.",
    preview: { menu: "13px", body: "13px", title: "22px" },
  },
  {
    id: "balanced",
    label: "Balanced",
    description: "Default — sidebar at 13px, body at 14px.",
    preview: { menu: "13px", body: "14px", title: "24px" },
  },
  {
    id: "comfortable",
    label: "Comfortable",
    description: "Larger type and spacing for readability.",
    preview: { menu: "14px", body: "15px", title: "26px" },
  },
];

function subscribe(callback: () => void) {
  window.addEventListener(TYPOGRAPHY_SCALE_CHANGE_EVENT, callback);
  window.addEventListener("storage", callback);
  return () => {
    window.removeEventListener(TYPOGRAPHY_SCALE_CHANGE_EVENT, callback);
    window.removeEventListener("storage", callback);
  };
}

function getSnapshot(): TypographyScale {
  return readTypographyScale();
}

function getServerSnapshot(): TypographyScale {
  return "balanced";
}

export function TypographyScalePicker() {
  const scale = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);

  return (
    <div className="space-y-4">
      <div className="grid items-stretch gap-3 md:grid-cols-2 xl:grid-cols-3">
        {OPTIONS.map((option) => {
          const selected = scale === option.id;
          return (
            <Button variant="unstyled"
              key={option.id}
              type="button"
              aria-pressed={selected}
              onClick={() => setTypographyScale(option.id)}
              className={cn(
                "w-full min-w-0 flex-col items-stretch justify-start gap-0 whitespace-normal rounded-xl border p-4 text-left transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 focus-visible:ring-offset-2",
                selected
                  ? "border-blue-600 bg-blue-50/80 ring-2 ring-blue-600/20"
                  : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50",
              )}
            >
              <span className="card-title block break-words text-[var(--text-primary)]">{option.label}</span>
              <span className="helper-text mt-1 block whitespace-normal break-words text-[var(--text-muted)]">{option.description}</span>
              <span className="meta-text mt-3 block w-full space-y-0.5 border-t border-slate-200 pt-2 text-[var(--text-secondary)]">
                <span className="flex justify-between gap-2"><span>Menu</span><span className="shrink-0 font-medium tabular-nums">{option.preview.menu}</span></span>
                <span className="flex justify-between gap-2"><span>Body</span><span className="shrink-0 font-medium tabular-nums">{option.preview.body}</span></span>
                <span className="flex justify-between gap-2"><span>Title</span><span className="shrink-0 font-medium tabular-nums">{option.preview.title}</span></span>
              </span>
            </Button>
          );
        })}
      </div>
      <p className="helper-text text-[var(--text-muted)]">
        Uses Inter across the app and JetBrains Mono for code, IDs, and logs. Saved in this browser only.
      </p>
    </div>
  );
}
