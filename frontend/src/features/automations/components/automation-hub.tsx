"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import {
  Activity,
  Check,
  CircleCheck,
  CircleX,
  GitBranch,
  Hourglass,
  LayoutTemplate,
  MessageSquare,
  MessagesSquare,
  Pause,
  PenLine,
  Play,
  Plus,
  Search,
  ShieldCheck,
  Ticket,
  Timer,
  Workflow,
  X,
  Zap,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { getCurrentUser } from "@/features/auth/api/auth-api";
import {
  automationKey,
  decideAutomationApproval,
  getAutomationMetrics,
  listAutomationApprovals,
  listAutomations,
  pauseAutomation,
  publishAutomation,
  resumeAutomation,
} from "../api/automation-api";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { AutomationWorkflow } from "../api/automation-api";

export function AutomationHub() {
  const queryClient = useQueryClient();
  const me = useQuery({ queryKey: ["me"], queryFn: getCurrentUser });
  const canManage = me.data?.role === "owner" || me.data?.role === "admin";
  const workflows = useQuery({ queryKey: automationKey, queryFn: listAutomations });
  const metrics = useQuery({ queryKey: [...automationKey, "metrics"], queryFn: () => getAutomationMetrics() });
  const approvals = useQuery({
    queryKey: [...automationKey, "approvals"],
    queryFn: () => listAutomationApprovals(),
    enabled: canManage,
    refetchInterval: 30_000,
  });

  const changeState = useMutation({
    mutationFn: async ({ workflow, action }: { workflow: AutomationWorkflow; action: "publish" | "pause" | "resume" }) => {
      if (action === "publish") await publishAutomation(workflow.id);
      else if (action === "pause") await pauseAutomation(workflow.id);
      else await resumeAutomation(workflow.id);
    },
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: automationKey }),
  });
  const decideApproval = useMutation({
    mutationFn: ({ approvalId, decision }: { approvalId: string; decision: "approve" | "reject" }) => {
      const approval = approvals.data?.find((item) => item.id === approvalId);
      if (!approval) throw new Error("Approval request is no longer available");
      return decideAutomationApproval(approval, decision);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: [...automationKey, "approvals"] });
      void queryClient.invalidateQueries({ queryKey: automationKey });
    },
  });

  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const allWorkflows = workflows.data ?? [];
  const counts = {
    all: allWorkflows.length,
    active: allWorkflows.filter((w) => w.status === "active").length,
    paused: allWorkflows.filter((w) => w.status === "paused").length,
    draft: allWorkflows.filter((w) => w.status === "draft").length,
  };
  const normalizedQuery = query.trim().toLowerCase();
  const visibleWorkflows = allWorkflows.filter(
    (w) =>
      (statusFilter === "all" || w.status === statusFilter) &&
      (!normalizedQuery || w.name.toLowerCase().includes(normalizedQuery) || summarizeWorkflow(w).toLowerCase().includes(normalizedQuery)),
  );
  const successRate =
    metrics.data && metrics.data.total > 0 ? `${Math.round((metrics.data.succeeded / metrics.data.total) * 100)}%` : "—";

  const kpis = [
    { label: "Executions", value: metrics.data?.total, hint: "Last 30 days", icon: Zap, tone: "bg-teal-50 text-teal-700" },
    { label: "Succeeded", value: metrics.data?.succeeded, hint: `${successRate} success rate`, icon: CircleCheck, tone: "bg-emerald-50 text-emerald-700" },
    { label: "Failed", value: metrics.data?.failed, hint: "Needs attention", icon: CircleX, tone: "bg-rose-50 text-rose-700" },
    { label: "Expired approvals", value: metrics.data?.expired, hint: "Not reviewed in time", icon: Hourglass, tone: "bg-amber-50 text-amber-700" },
    {
      label: "Average duration",
      value: metrics.data?.average_duration_ms == null ? "—" : `${metrics.data.average_duration_ms} ms`,
      hint: "Per execution",
      icon: Timer,
      tone: "bg-indigo-50 text-indigo-700",
    },
  ];

  return (
    <div className="h-full overflow-y-auto bg-slate-50/60 text-foreground">
      <header className="relative overflow-hidden border-b border-slate-200 bg-white">
        <div aria-hidden className="pointer-events-none absolute inset-0 bg-[radial-gradient(ellipse_at_top_right,rgba(20,184,166,0.10),transparent_55%)]" />
        <div className="relative mx-auto flex max-w-7xl flex-wrap items-end justify-between gap-4 px-4 py-6 sm:px-6">
          <div className="flex items-start gap-3">
            <span className="grid size-11 shrink-0 place-items-center rounded-xl bg-gradient-to-br from-teal-500 to-teal-700 text-white shadow-sm shadow-teal-700/20">
              <Workflow size={20} aria-hidden />
            </span>
            <div>
              <p className="text-xs font-semibold uppercase tracking-wider text-teal-700">Automations</p>
              <h1 className="mt-0.5 text-2xl font-semibold tracking-tight text-slate-900">Workflows</h1>
              <p className="mt-1 max-w-xl text-sm text-slate-500">Triggers, conditions and actions for your inbox. Publish a workflow to make it live.</p>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Link
              href="/dashboard/automations/templates"
              className="inline-flex h-9 items-center gap-2 rounded-lg border border-slate-200 bg-white px-3.5 text-sm font-medium text-slate-700 shadow-sm transition hover:border-slate-300 hover:bg-slate-50"
            >
              <LayoutTemplate size={16} aria-hidden /> Browse templates
            </Link>
            {canManage && (
              <Link
                href="/dashboard/automations?edit=new"
                className="inline-flex h-9 items-center gap-2 rounded-lg bg-teal-700 px-3.5 text-sm font-medium text-white shadow-sm shadow-teal-700/20 transition hover:bg-teal-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-500/40"
              >
                <Plus size={16} aria-hidden /> New workflow
              </Link>
            )}
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-6">
        <section aria-label="Automation performance, last 30 days" className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          {kpis.map(({ label, value, hint, icon: Icon, tone }) => (
            <article key={label} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm shadow-slate-200/40">
              <div className="flex items-center justify-between gap-2">
                <p className="text-xs font-medium text-slate-500">{label}</p>
                <span className={`grid size-7 place-items-center rounded-lg ${tone}`}>
                  <Icon size={15} aria-hidden />
                </span>
              </div>
              <p className="mt-2 text-2xl font-semibold tabular-nums tracking-tight text-slate-900">
                {metrics.isPending ? <span className="inline-block h-7 w-12 animate-pulse rounded bg-slate-100" /> : metrics.isError ? "—" : value ?? 0}
              </p>
              <p className="mt-0.5 text-[11px] text-slate-400">{hint}</p>
            </article>
          ))}
        </section>

        {canManage && (
          <section aria-labelledby="automation-approvals-heading" className="rounded-xl border border-amber-200 bg-gradient-to-br from-amber-50 to-white p-4 shadow-sm sm:p-5">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="flex items-start gap-3">
                <span className="grid size-9 place-items-center rounded-lg bg-amber-100 text-amber-800">
                  <ShieldCheck size={18} aria-hidden />
                </span>
                <div>
                  <h2 id="automation-approvals-heading" className="text-sm font-semibold text-slate-900">Needs your review</h2>
                  <p className="mt-0.5 text-xs text-slate-600">Workflow runs pause at approval steps. Later actions run only after approval.</p>
                </div>
              </div>
              <span className="rounded-full border border-amber-200 bg-white px-2.5 py-1 text-xs font-semibold text-amber-900">
                {approvals.data?.length ?? (approvals.isPending ? "…" : 0)} pending
              </span>
            </div>
            {approvals.isError ? (
              <p role="alert" className="mt-4 rounded-lg bg-white p-3 text-sm text-red-700">Could not load workflow approvals.</p>
            ) : approvals.isPending ? (
              <p role="status" className="mt-4 rounded-lg bg-white p-3 text-sm text-slate-500">Loading approvals…</p>
            ) : approvals.data.length === 0 ? (
              <p className="mt-4 flex items-center gap-2 rounded-lg bg-white/80 p-3 text-sm text-slate-600">
                <Check size={15} className="text-emerald-600" aria-hidden /> No workflow approvals are waiting.
              </p>
            ) : (
              <ul className="mt-4 space-y-3">
                {approvals.data.map((approval) => (
                  <li key={approval.id} className="flex flex-col justify-between gap-3 rounded-lg border border-amber-200 bg-white p-3 sm:flex-row sm:items-center">
                    <div className="min-w-0">
                      <p className="text-sm font-semibold text-slate-900">{approval.summary}</p>
                      <p className="mt-0.5 truncate text-xs text-slate-600">{approval.workflow_name} · {approval.ticket_subject}</p>
                      {approval.detail && <p className="mt-1 whitespace-pre-wrap text-xs text-slate-600">{approval.detail}</p>}
                      <p className="mt-1 text-[11px] text-slate-400">Ticket {approval.ticket_id.slice(0, 8)} · requested {new Date(approval.created_at).toLocaleString()} · review by {new Date(approval.expires_at).toLocaleString()}</p>
                    </div>
                    <div className="flex shrink-0 gap-2">
                      <Button type="button" size="sm" disabled={decideApproval.isPending} onClick={() => decideApproval.mutate({ approvalId: approval.id, decision: "approve" })}>
                        <Check size={14} /> Approve
                      </Button>
                      <Button type="button" size="sm" variant="secondary" disabled={decideApproval.isPending} onClick={() => decideApproval.mutate({ approvalId: approval.id, decision: "reject" })}>
                        <X size={14} /> Reject
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
            {decideApproval.isError && <p role="alert" className="mt-3 text-sm text-red-700">Could not save your decision. Refresh the queue and try again.</p>}
          </section>
        )}

        <section aria-labelledby="workflow-list-heading" className="rounded-xl border border-slate-200 bg-white shadow-sm shadow-slate-200/40">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 px-4 py-3.5 sm:px-5">
            <div>
              <h2 id="workflow-list-heading" className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <GitBranch size={16} className="text-slate-500" aria-hidden /> Workflows
              </h2>
              <p className="mt-0.5 text-xs text-slate-500">Drafts do not run until published.</p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <div role="tablist" aria-label="Filter workflows by status" className="flex rounded-lg bg-slate-100 p-0.5">
                {STATUS_FILTERS.map(([id, label]) => (
                  <button
                    key={id}
                    type="button"
                    role="tab"
                    aria-selected={statusFilter === id}
                    onClick={() => setStatusFilter(id)}
                    className={`rounded-md px-2.5 py-1 text-xs font-medium transition ${statusFilter === id ? "bg-white text-slate-900 shadow-sm" : "text-slate-500 hover:text-slate-800"}`}
                  >
                    {label} <span className="tabular-nums text-slate-400">{counts[id]}</span>
                  </button>
                ))}
              </div>
              <div className="relative">
                <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400" aria-hidden />
                <input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Search workflows"
                  aria-label="Search workflows"
                  className="h-8 w-52 rounded-lg border border-slate-200 bg-white pl-8 pr-2.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-teal-500 focus:outline-none focus:ring-2 focus:ring-teal-500/20"
                />
              </div>
            </div>
          </div>

          <div className="p-4 sm:p-5">
            {workflows.isPending ? (
              <div role="status" aria-label="Loading workflows…" className="grid gap-3 md:grid-cols-2">
                {[0, 1, 2, 3].map((i) => (
                  <div key={i} className="h-32 animate-pulse rounded-xl bg-slate-100" />
                ))}
              </div>
            ) : workflows.isError ? (
              <div role="alert" className="flex items-center justify-between gap-3 rounded-xl bg-red-50 p-4 text-sm text-red-700">
                Could not load workflows.
                <Button type="button" size="sm" variant="secondary" onClick={() => void workflows.refetch()}>Retry</Button>
              </div>
            ) : allWorkflows.length === 0 ? (
              <div className="rounded-xl border border-dashed border-slate-300 bg-slate-50/50 p-10 text-center">
                <span className="mx-auto grid size-12 place-items-center rounded-xl bg-white text-teal-700 shadow-sm">
                  <Workflow aria-hidden />
                </span>
                <p className="mt-4 text-sm font-semibold text-slate-800">No workflows yet</p>
                <p className="mt-1 text-sm text-slate-500">{canManage ? "Create a workflow to route and update tickets automatically." : "An admin can create workflows for this workspace."}</p>
                {canManage && (
                  <div className="mt-5 flex justify-center gap-2">
                    <Link href="/dashboard/automations/templates" className="inline-flex h-9 items-center gap-2 rounded-lg border border-slate-200 bg-white px-3.5 text-sm font-medium text-slate-700 hover:bg-slate-50">
                      <LayoutTemplate size={16} aria-hidden /> Start from a template
                    </Link>
                  </div>
                )}
              </div>
            ) : visibleWorkflows.length === 0 ? (
              <p className="rounded-xl bg-slate-50 p-8 text-center text-sm text-slate-500">No workflows match your filters.</p>
            ) : (
              <ul className="grid gap-3 md:grid-cols-2">
                {visibleWorkflows.map((workflow) => (
                  <li key={workflow.id}>
                    <WorkflowListRow workflow={workflow} canManage={canManage} onState={(action) => changeState.mutate({ workflow, action })} pending={changeState.isPending} />
                  </li>
                ))}
              </ul>
            )}
            {changeState.isError && <p role="alert" className="mt-3 text-sm text-red-700">Could not update the workflow state. Try again.</p>}
          </div>
        </section>

        <p className="flex items-center gap-2 text-[11px] text-slate-500">
          <Activity size={14} className="shrink-0 text-slate-400" aria-hidden /> Published workflows run on their configured customer-message events.
        </p>
      </div>
    </div>
  );
}

type StatusFilter = "all" | "active" | "paused" | "draft";
const STATUS_FILTERS: ReadonlyArray<readonly [StatusFilter, string]> = [
  ["all", "All"],
  ["active", "Active"],
  ["paused", "Paused"],
  ["draft", "Drafts"],
];

const STATUS_STYLES: Record<string, { dot: string; badge: string }> = {
  active: { dot: "bg-emerald-500", badge: "bg-emerald-50 text-emerald-800 ring-emerald-600/15" },
  paused: { dot: "bg-amber-500", badge: "bg-amber-50 text-amber-900 ring-amber-600/15" },
  draft: { dot: "bg-slate-400", badge: "bg-slate-100 text-slate-600 ring-slate-500/15" },
};

function summarizeWorkflow(workflow: AutomationWorkflow) {
  const defs = workflow.definition;
  const trig = defs.trigger.kind === "customer_message_received"
    ? "Customer message"
    : defs.trigger.kind === "conversation_started"
      ? "Conversation started"
      : "Inbound ticket created";
  const conds = defs.conditions?.length ?? 0;
  const actLabel = (a: AutomationWorkflow["definition"]["actions"][number]): string => {
    switch (a.kind) {
      case "set_priority":
        return `Priority → ${a.value}`;
      case "assign_to_user":
        return "Assign teammate";
      case "assign_to_team":
        return "Assign support team";
      case "set_ticket_status":
        return `Status → ${a.value}`;
      case "set_conversation_ai_mode":
        return `AI mode → ${a.mode}`;
      case "route_to_ai_bot":
        return "Route to selected AI bot";
      case "restore_widget_bot_routing":
        return "Restore widget bot routing";
      case "add_internal_note":
        return "Internal note";
      case "require_human_approval":
        return `Owner/Admin review: ${a.summary}`;
      case "lookup_shopify_order":
        return "Shopify order lookup";
      case "search_shopify_catalog":
        return "Shopify catalog search";
      case "request_commerce_approval":
        return "Cancellation review";
    }
  };
  const acts = defs.actions.map(actLabel).join("; ");
  return `${trig}${conds ? ` · ${conds} condition${conds === 1 ? "" : "s"}` : " · all messages"} · ${acts}`;
}

function WorkflowListRow({
  workflow,
  canManage,
  onState,
  pending,
}: {
  workflow: AutomationWorkflow;
  canManage: boolean;
  onState: (action: "publish" | "pause" | "resume") => void;
  pending: boolean;
}) {
  const action = workflow.status === "draft" || workflow.has_unpublished_changes ? "publish" : workflow.status === "active" ? "pause" : "resume";
  const actionLabel = action === "publish" ? (workflow.published_version ? "Publish update" : "Publish") : action === "pause" ? "Pause" : "Resume";
  const style = STATUS_STYLES[workflow.status] ?? STATUS_STYLES.draft;
  const TriggerIcon = workflow.definition.trigger.kind === "customer_message_received" ? MessageSquare : workflow.definition.trigger.kind === "conversation_started" ? MessagesSquare : Ticket;
  return (
    <article className="group flex h-full flex-col justify-between gap-4 rounded-xl border border-slate-200 bg-white p-4 transition hover:-translate-y-px hover:border-teal-200 hover:shadow-md hover:shadow-slate-200/60">
      <div className="flex min-w-0 items-start gap-3">
        <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-slate-100 text-slate-600 transition group-hover:bg-teal-50 group-hover:text-teal-700">
          <TriggerIcon size={17} aria-hidden />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <Link href={`/dashboard/automations/${encodeURIComponent(workflow.id)}`} className="truncate text-sm font-semibold text-slate-900 hover:text-teal-800 hover:underline">
              {workflow.name}
            </Link>
            <span className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[10px] font-medium capitalize ring-1 ring-inset ${style.badge}`}>
              <span className={`size-1.5 rounded-full ${style.dot}`} aria-hidden />
              {workflow.status}
            </span>
            {workflow.has_unpublished_changes && workflow.status !== "draft" && (
              <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-[10px] font-medium text-indigo-700 ring-1 ring-inset ring-indigo-600/15">Unpublished changes</span>
            )}
          </div>
          <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-slate-500">{summarizeWorkflow(workflow)}</p>
        </div>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-3">
        <p className="text-[11px] text-slate-400">Published v{workflow.published_version ?? "—"} · Draft v{workflow.draft_version}</p>
        <div className="flex flex-wrap gap-2">
          <Link
            href={`/dashboard/automations?edit=${encodeURIComponent(workflow.id)}`}
            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <PenLine size={13} aria-hidden /> Open in builder
          </Link>
          {canManage && (
            <Button size="sm" variant={action === "pause" ? "secondary" : "primary"} type="button" disabled={pending} onClick={() => onState(action)}>
              {action === "pause" ? <Pause size={14} /> : <Play size={14} />} {actionLabel}
            </Button>
          )}
        </div>
      </div>
    </article>
  );
}
