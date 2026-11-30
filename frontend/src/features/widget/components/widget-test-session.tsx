"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { CircleAlert, FlaskConical, ShieldCheck } from "lucide-react";
import type { WidgetTestSession as WidgetTestSessionData } from "@/features/integrations/api/widget-api";
import { WidgetTestAutomationRuns } from "./widget-test-automation-runs";

const TEST_SESSION_KEY = "supportpilot-widget-test-session";

function isWidgetTestSession(value: unknown): value is WidgetTestSessionData {
  if (!value || typeof value !== "object") return false;
  return "public_id" in value && typeof value.public_id === "string"
    && "test_session_id" in value && typeof value.test_session_id === "string"
    && "test_token" in value && typeof value.test_token === "string"
    && "expires_at" in value && typeof value.expires_at === "string";
}

export function WidgetTestSession() {
  const [session, setSession] = useState<WidgetTestSessionData | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let script: HTMLScriptElement | null = null;
    try {
      const raw = sessionStorage.getItem(TEST_SESSION_KEY);
      const parsed: unknown = raw ? JSON.parse(raw) : null;
      if (!isWidgetTestSession(parsed) || new Date(parsed.expires_at).getTime() <= Date.now()) {
        setError(true);
        return;
      }
      setSession(parsed);
      script = document.createElement("script");
      script.src = `${window.location.origin}/supportpilot-widget.js`;
      script.async = true;
      script.dataset.widgetId = parsed.public_id;
      script.dataset.apiBase = `${window.location.origin}/api`;
      script.dataset.widgetTestToken = parsed.test_token;
      script.dataset.widgetTestSessionId = parsed.test_session_id;
      document.body.appendChild(script);
    } catch {
      setError(true);
    }
    return () => {
      script?.remove();
      document.getElementById("supportpilot-widget-host")?.remove();
    };
  }, []);

  return <main className="mx-auto w-full max-w-4xl space-y-6 px-4 py-8 sm:px-6 xl:ml-8 xl:mr-[420px] xl:w-[calc(100%-460px)] xl:max-w-none">
    <Link href="/dashboard/widget" className="inline-flex min-h-10 items-center rounded-lg px-3 text-sm font-semibold text-blue-700 hover:bg-blue-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600">← Back to Chat widget</Link>
    {error ? <section role="alert" className="rounded-2xl border border-amber-200 bg-amber-50 p-6 text-amber-950">
        <div className="flex items-start gap-3"><CircleAlert className="mt-0.5 shrink-0" size={20}/><div><h1 className="text-lg font-semibold">Test session unavailable</h1><p className="mt-1 text-sm leading-6">This test chat has expired or is missing. Start a fresh session from the Chat widget page.</p><Link href="/dashboard/widget" className="mt-4 inline-flex h-9 items-center rounded-lg bg-blue-700 px-4 text-sm font-semibold text-white hover:bg-blue-800">Return to Chat widget</Link></div></div>
    </section> : <>
      <header className="rounded-2xl border border-indigo-200 bg-indigo-50 p-5 sm:p-6">
        <p className="flex items-center gap-2 text-sm font-semibold text-indigo-800"><FlaskConical size={17}/> SupportPilot test chat</p>
        <h1 className="mt-2 text-2xl font-bold tracking-tight text-slate-950">Exercise the real widget flow</h1>
        <p className="mt-2 max-w-2xl text-sm leading-6 text-slate-700">The storefront widget runtime is open as a synthetic visitor. Messages use your configured widget routing and create a clearly marked [TEST] Inbox ticket.</p>
        <div className="mt-4 flex items-start gap-2 rounded-xl border border-indigo-200 bg-white/80 p-3 text-xs leading-5 text-slate-700"><ShieldCheck size={15} className="mt-0.5 shrink-0 text-indigo-700"/><span>Published workflow triggers and conditions run on this synthetic [TEST] ticket. The ticket, workflow execution, and activity records are saved for review; selected business actions are not applied to ticket/order/customer data; see what each workflow would do under Workflow runs below. Cancellation checks use a synthetic verified order to exercise authorization and eligibility only. No approval request, email, customer contact, Shopify API call, or CommerceAction is created. The session token expires after 30 minutes.</span></div>
      </header>
      <section className="rounded-2xl border border-slate-200 bg-white p-5 text-sm leading-6 text-slate-600">
        <h2 className="font-semibold text-slate-900">Start chatting</h2>
        <p className="mt-1">The widget launcher opens automatically in the lower-right corner. If it is not visible, reload this page or start a new test session.</p>
        {session && <p className="mt-3 text-xs text-slate-500">Synthetic visitor reference: <code className="rounded bg-slate-100 px-1.5 py-0.5">{session.test_session_id.slice(0, 8)}</code></p>}
      </section>
      {session && <WidgetTestAutomationRuns sessionId={session.test_session_id}/>}
    </>}
  </main>;
}
