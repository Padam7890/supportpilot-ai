"use client";

import { useQuery } from "@tanstack/react-query";
import { CircleAlert, Loader2, Workflow } from "lucide-react";
import { listAutomationTestRuns, type AutomationTestRun } from "@/features/automations/api/automation-api";

const POLL_INTERVAL_MS = 3000;

const OUTCOME_LABELS: Record<string, { label: string; tone: string }> = {
  simulated: { label: "Would run", tone: "bg-indigo-50 text-indigo-800 ring-indigo-600/15" },
  applied: { label: "Applied", tone: "bg-emerald-50 text-emerald-800 ring-emerald-600/15" },
  skipped: { label: "Skipped", tone: "bg-slate-100 text-slate-600 ring-slate-500/15" },
  waiting_approval: { label: "Needs approval", tone: "bg-amber-50 text-amber-800 ring-amber-600/15" },
};

const ACTION_LABELS: Record<string, string> = {
  set_conversation_ai_mode: "Change AI mode",
  add_internal_note: "Add internal note",
  set_ticket_priority: "Set priority",
  set_ticket_status: "Set status",
  assign_ticket: "Assign ticket",
  assign_team: "Assign team",
  route_to_ai_bot: "Route to AI bot",
  request_commerce_approval: "Request approval",
  conditions: "Conditions",
};

function actionLabel(action: string): string {
  return ACTION_LABELS[action] ?? action.replaceAll("_", " ");
}

function runSummary(run: AutomationTestRun): { matched: boolean; text: string } {
  const notMatched = run.result.find((step) => step.action === "conditions" && step.outcome === "skipped");
  if (notMatched) return { matched: false, text: "Conditions did not match this message" };
  if (run.status === "queued" || run.status === "running") return { matched: true, text: "Running…" };
  if (run.status === "failed") return { matched: true, text: `Failed${run.error_code ? `: ${run.error_code}` : ""}` };
  return { matched: true, text: "Matched — actions below were simulated, not applied" };
}

function RunCard({ run }: { run: AutomationTestRun }) {
  const summary = runSummary(run);
  const steps = run.result.filter((step) => !["test_sandbox", "branch_selection", "conditions"].includes(step.action));
  return <li className="rounded-xl border border-slate-200 bg-white p-3">
    <div className="flex items-center justify-between gap-2">
      <p className="truncate text-sm font-semibold text-slate-900">{run.workflow_name}</p>
      <time className="shrink-0 text-[11px] text-slate-400">{new Date(run.created_at).toLocaleTimeString()}</time>
    </div>
    <p className={`mt-0.5 text-xs ${summary.matched ? "text-slate-600" : "text-slate-400"}`}>{summary.text}</p>
    {summary.matched && steps.length > 0 && <ul className="mt-2 space-y-1">
      {steps.map((step, index) => {
        const outcome = OUTCOME_LABELS[step.outcome] ?? OUTCOME_LABELS.skipped;
        return <li key={`${step.action}-${index}`} className="flex items-center justify-between gap-2 text-xs">
          <span className="text-slate-700">{actionLabel(step.action)}</span>
          <span className={`rounded-full px-2 py-0.5 text-[10px] font-medium ring-1 ring-inset ${outcome.tone}`}>{outcome.label}</span>
        </li>;
      })}
    </ul>}
  </li>;
}

export function WidgetTestAutomationRuns({ sessionId }: { sessionId: string }) {
  const runs = useQuery({
    queryKey: ["automation-test-runs", sessionId],
    queryFn: () => listAutomationTestRuns(sessionId),
    refetchInterval: POLL_INTERVAL_MS,
    refetchIntervalInBackground: true,
  });

  return <section className="rounded-2xl border border-slate-200 bg-white p-5" aria-live="polite">
    <h2 className="flex items-center gap-2 font-semibold text-slate-900"><Workflow size={17} className="text-indigo-700"/> Workflow runs in this test</h2>
    <p className="mt-1 text-xs leading-5 text-slate-500">Each message you send is checked against your published workflows. Matching actions are simulated here and not applied to your inbox.</p>
    <div className="mt-4">
      {runs.isPending ? <p className="flex items-center gap-2 text-sm text-slate-500"><Loader2 size={15} className="animate-spin"/> Loading workflow runs…</p>
        : runs.isError ? <p role="alert" className="flex items-center gap-2 text-sm text-amber-800"><CircleAlert size={15}/> Could not load workflow runs. Retrying…</p>
        : runs.data.length === 0 ? <p className="rounded-xl border border-dashed border-slate-200 p-4 text-center text-sm text-slate-500">No workflows have run yet. Send a message in the chat to try them.</p>
        : <ul className="space-y-2">{runs.data.map((run) => <RunCard key={run.id} run={run}/>)}</ul>}
    </div>
  </section>;
}
