"use client";

import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { Check, CircleAlert, MessageCircle, TestTube2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api/errors";
import { createWidgetTestSession } from "@/features/integrations/api/widget-api";
import { StorefrontWidgetCard } from "@/features/integrations/components/storefront-widget-card";
import { WidgetPreview } from "./widget-preview";
import type { WidgetPreviewDraft } from "../types/widget-preview";

export function WidgetWorkspace() {
  const [previewDraft, setPreviewDraft] = useState<WidgetPreviewDraft>();
  const router = useRouter();
  const testSession = useMutation({
    mutationFn: createWidgetTestSession,
    onSuccess: (session) => {
      sessionStorage.setItem("supportpilot-widget-test-session", JSON.stringify(session));
      router.push("/dashboard/widget/test");
    },
  });

  return <div className="mx-auto w-full max-w-[1560px] space-y-6 pb-8">
    <header className="flex flex-col gap-5 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:flex-row sm:items-center sm:justify-between sm:p-6">
      <div><p className="flex items-center gap-2 text-sm font-semibold text-blue-700"><MessageCircle size={16}/> Customer experience</p><h1 className="mt-2 text-3xl font-bold tracking-tight text-slate-950">Chat widget</h1><p className="mt-2 max-w-2xl text-sm leading-6 text-slate-600">Configure and install the storefront chat, or launch the real widget in a clearly marked test session.</p></div>
      <div className="flex shrink-0 flex-col items-start gap-2 sm:items-end">
        <Button type="button" onClick={() => testSession.mutate()} disabled={testSession.isPending} className="gap-2">{testSession.isPending ? <span className="size-4 animate-spin rounded-full border-2 border-white/40 border-t-white"/> : <TestTube2 size={16}/>} {testSession.isPending ? "Preparing test chat…" : "Open test chat"}</Button>
        <p className="max-w-sm text-xs leading-5 text-slate-500 sm:text-right">Creates a synthetic customer and a [TEST] Inbox ticket. No contact details or automation workflows are used. Session expires after 30 minutes.</p>
      </div>
    </header>
    {testSession.isError && <p role="alert" className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 p-3 text-sm text-red-700"><CircleAlert size={16} className="mt-0.5 shrink-0"/>{testSession.error instanceof ApiError ? testSession.error.message : "A test chat could not be started. Check that the widget exists and is enabled."}</p>}
    <ol aria-label="Widget setup steps" className="grid gap-3 md:grid-cols-3">
      <li className="flex gap-3 rounded-xl border border-slate-200 bg-white p-4"><span className="grid size-8 shrink-0 place-items-center rounded-lg bg-blue-50 text-sm font-bold text-blue-700">1</span><span><strong className="block text-sm text-slate-900">Configure</strong><span className="mt-1 block text-xs leading-5 text-slate-600">Set the allowed storefront origin, greeting, and bot behavior. Save only when you intend to update the live widget.</span></span></li>
      <li className="flex gap-3 rounded-xl border border-slate-200 bg-white p-4"><span className="grid size-8 shrink-0 place-items-center rounded-lg bg-blue-50 text-sm font-bold text-blue-700">2</span><span><strong className="block text-sm text-slate-900">Install</strong><span className="mt-1 block text-xs leading-5 text-slate-600">Add the embed snippet to your Shopify theme using a deployed HTTPS app host.</span></span></li>
      <li className="flex gap-3 rounded-xl border border-slate-200 bg-white p-4"><span className="grid size-8 shrink-0 place-items-center rounded-lg bg-emerald-50 text-sm font-bold text-emerald-700"><Check size={16}/></span><span><strong className="block text-sm text-slate-900">Verify</strong><span className="mt-1 block text-xs leading-5 text-slate-600">Use Open test chat to exercise the real widget runtime before installing on your storefront.</span></span></li>
    </ol>
    <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1.1fr)_minmax(340px,0.9fr)]">
      <div className="min-w-0"><StorefrontWidgetCard onPreviewChange={setPreviewDraft}/></div>
      <div className="min-w-0 xl:sticky xl:top-4"><WidgetPreview draftSettings={previewDraft}/></div>
    </div>
  </div>;
}
