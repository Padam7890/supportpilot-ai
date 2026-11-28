"use client";

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { z } from "zod";
import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { Bell, Building2, Clock3, Copy, MailPlus, MessageCircle, PenLine, Plug, Search, ShieldCheck, Sparkles, Type, UserRound, Users } from "lucide-react";
import { TypographyScalePicker } from "./typography-scale-picker";
import { ApiError } from "@/lib/api/errors";
import { formatDate } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input, Select } from "@/components/ui/input";
import { Panel, PanelBody, PanelHeader } from "@/components/ui/panel";
import { createInvitation, getOrganization, listInvitations, listMembers, revokeInvitation, updateMember as patchMember, updateOrganization } from "../api/organization-api";
import { getCurrentUser } from "@/features/auth/api/auth-api";
import { inviteSchema, organizationSchema } from "../schemas/organization.schema";
import { ShopifyIntegrationCard } from "@/features/integrations/components/shopify-integration-card";
import { ProviderOverview } from "@/features/integrations/components/provider-overview";
import { StorefrontWidgetCard } from "@/features/integrations/components/storefront-widget-card";
import { RecommendationSettingsCard } from "@/features/recommendations/components/recommendation-settings-card";
import { SecuritySessions } from "@/features/auth/components/security-sessions";
import { TeamRoutingSettings } from "./team-routing-settings";
import { FirstResponseSlaSettings } from "./first-response-sla-settings";
import { SavedRepliesSettings } from "./saved-replies-settings";
import { WorkspaceAuditHistory } from "./workspace-audit-history";
import { NotificationPreferences } from "@/features/notifications/components/notification-preferences";
import { settingsSectionFromHash, settingsSectionHash, type SettingsSection } from "../utils/settings-section";

type SettingsNavigationItem = { id: SettingsSection; label: string; icon: typeof Building2 };

const settingsGroups: { label: string; items: SettingsNavigationItem[] }[] = [
  { label: "Workspace", items: [{ id: "general", label: "General", icon: Building2 }, { id: "appearance", label: "Appearance", icon: Type }, { id: "team", label: "Team & roles", icon: Users }, { id: "sla", label: "Inbox & SLAs", icon: Clock3 }, { id: "saved-replies", label: "Saved replies", icon: PenLine }, { id: "security", label: "Security", icon: ShieldCheck }, { id: "notifications", label: "Notifications", icon: Bell }] },
  { label: "AI", items: [{ id: "recommendations", label: "Recommendations", icon: Sparkles }] },
  { label: "Channels", items: [{ id: "widget", label: "Chat widget", icon: MessageCircle }, { id: "shopify", label: "Integrations", icon: Plug }] },
];

export default function SettingsPage() {
  const queryClient = useQueryClient();
  const [inviteLink, setInviteLink] = useState("");
  const [activeSection, setActiveSection] = useState<SettingsSection>("general");
  const [settingsSearch, setSettingsSearch] = useState("");
  useEffect(() => {
    const syncSectionFromLocation = () => {
      const section = settingsSectionFromHash(window.location.hash);
      if (section) setActiveSection(section);
    };
    syncSectionFromLocation();
    window.addEventListener("popstate", syncSectionFromLocation);
    window.addEventListener("hashchange", syncSectionFromLocation);
    return () => {
      window.removeEventListener("popstate", syncSectionFromLocation);
      window.removeEventListener("hashchange", syncSectionFromLocation);
    };
  }, []);
  const me = useQuery({ queryKey: ["me"], queryFn: getCurrentUser });
  const currentRole = me.data?.role;
  const canManageSettings = currentRole === "owner" || currentRole === "admin";
  const visibleSection: SettingsSection = canManageSettings
    ? activeSection
    : activeSection === "appearance"
      ? "appearance"
      : activeSection === "notifications"
        ? "notifications"
        : "security";
  const organization = useQuery({ queryKey: ["organization"], queryFn: getOrganization, enabled: canManageSettings });
  const members = useQuery({ queryKey: ["users"], queryFn: listMembers, enabled: canManageSettings && visibleSection === "team" });
  const invitations = useQuery({ queryKey: ["invitations"], queryFn: listInvitations, enabled: canManageSettings && visibleSection === "team" });
  const pendingInvitations = invitations.data?.filter((row) => !row.accepted_at && !row.revoked_at) ?? [];
  const teamForm = useForm<z.infer<typeof inviteSchema>>({ resolver: zodResolver(inviteSchema), defaultValues: { role: "agent" } });
  const orgForm = useForm<z.infer<typeof organizationSchema>>({ resolver: zodResolver(organizationSchema), mode: "onChange", defaultValues: { name: "" } });
  useEffect(() => {
    if (organization.data) orgForm.reset({ name: organization.data.name });
  }, [organization.data, orgForm]);
  const availableGroups = canManageSettings
    ? settingsGroups
    : [{ label: "Account", items: settingsGroups[0].items.filter((item) => item.id === "security" || item.id === "appearance" || item.id === "notifications") }];
  const searchTerm = settingsSearch.trim().toLocaleLowerCase();
  const visibleGroups = availableGroups
    .map((group) => ({
      ...group,
      items: group.items.filter((item) =>
        !searchTerm || `${group.label} ${item.label}`.toLocaleLowerCase().includes(searchTerm),
      ),
    }))
    .filter((group) => group.items.length > 0);
  function selectSection(section: SettingsSection) {
    window.history.pushState(null, "", settingsSectionHash(section));
    setActiveSection(section);
    window.dispatchEvent(new Event("hashchange"));
  }
  const canGrantAdmin = currentRole === "owner";
  const invite = useMutation({
    mutationFn: createInvitation,
    onSuccess: async (result) => {
      teamForm.reset({ role: "agent", email: "" });
      setInviteLink(`${window.location.origin}/invite/${result.invite_token}`);
      await queryClient.invalidateQueries({ queryKey: ["invitations"] });
    },
  });
  const updateMember = useMutation({
    mutationFn: ({ id, changes }: { id: string; changes: { role?: string; is_active?: boolean } }) => patchMember(id, changes),
    onSuccess: async () => { await queryClient.invalidateQueries({ queryKey: ["users"] }); await queryClient.invalidateQueries({ queryKey: ["me"] }); },
  });
  const updateOrg = useMutation({
    mutationFn: updateOrganization,
    onSuccess: async (saved) => { queryClient.setQueryData(["organization"], saved); await queryClient.invalidateQueries({ queryKey: ["me"] }); },
  });
  const revokeInvite = useMutation({
    mutationFn: revokeInvitation,
    onSuccess: async () => queryClient.invalidateQueries({ queryKey: ["invitations"] }),
  });

  return (
    <div className="mx-auto max-w-[1320px] space-y-6">
      <header className="border-b border-slate-200 pb-5">
        <p className="text-xs font-semibold uppercase tracking-[0.14em] text-blue-700">Workspace</p>
        <h1 className="page-title mt-1.5 text-[28px] sm:text-[30px]">Settings</h1>
        <p className="page-subtitle mt-1.5 max-w-2xl">{canManageSettings ? "Manage your workspace, team, AI recommendations, and connected channels." : "Manage appearance, security, and active sign-in sessions."}</p>
      </header>
      <section aria-label="Settings" className="grid min-w-0 grid-cols-1 items-start gap-5 lg:grid-cols-[13.5rem_minmax(0,1fr)] lg:gap-8 xl:gap-10">
          <aside aria-label="Settings sections" className="min-w-0 border-b border-slate-200 pb-4 lg:sticky lg:top-20 lg:border-0 lg:pb-0">
            <label className="relative mb-3 block max-w-sm lg:max-w-none">
              <Search size={15} aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-slate-400"/>
              <Input
                type="search"
                aria-label="Search settings"
                value={settingsSearch}
                onChange={(event) => setSettingsSearch(event.target.value)}
                placeholder="Search settings"
                className="pl-9"
              />
            </label>
            <nav className="flex gap-4 overflow-x-auto pb-1 lg:block lg:space-y-5 lg:overflow-visible lg:pb-0" aria-label="Settings navigation">
              {visibleGroups.map((group) => <div key={group.label} className="shrink-0 space-y-1 lg:space-y-1.5"><p className="px-3 text-[10px] font-bold uppercase tracking-[.13em] text-slate-500">{group.label}</p><div className="flex gap-1.5 lg:block lg:space-y-0.5">{group.items.map((item) => {
                const Icon = item.icon;
                const sectionId = item.id;
                const selected = sectionId === visibleSection;
                const sharedClass = `flex min-h-9 items-center justify-start gap-2.5 whitespace-nowrap rounded-lg px-3 py-2 text-[13px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-600 focus-visible:ring-offset-2 ${selected ? "bg-blue-50 text-blue-950 ring-1 ring-inset ring-blue-200" : "text-slate-600 hover:bg-slate-100 hover:text-slate-950"}`;
                return <Button variant="unstyled" key={sectionId} type="button" aria-current={selected ? "page" : undefined} aria-controls="settings-content" onClick={() => selectSection(sectionId)} className={`${sharedClass} w-full text-left`}><Icon size={16} className="shrink-0"/><span className="min-w-0 flex-1">{item.label}</span></Button>;
              })}</div></div>)}
            </nav>
            {visibleGroups.length === 0 && <p role="status" className="px-3 py-2 text-sm text-slate-600">No settings match “{settingsSearch}”.</p>}
          </aside>
          <main id="settings-content" className="min-w-0 max-w-5xl" aria-live="polite">
            <div className="mb-5 border-b border-slate-200 pb-4"><h2 className="text-xl font-semibold tracking-tight text-slate-950">{sectionTitle(visibleSection)}</h2><p className="page-subtitle mt-1.5 max-w-3xl">{sectionDescription(visibleSection)}</p></div>
            {visibleSection === "appearance" && (
              <Panel>
                <PanelHeader
                  title="Typography"
                  description="Choose how dense type and spacing feel in your dashboard."
                  action={<span className="grid size-9 place-items-center rounded-xl bg-blue-50 text-blue-700"><Type size={18}/></span>}
                />
                <PanelBody>
                  <TypographyScalePicker />
                </PanelBody>
              </Panel>
            )}
            {visibleSection === "general" && <Panel><PanelHeader title="Workspace details" description="Basic information visible to your team." action={<span className="grid size-9 place-items-center rounded-xl bg-blue-50 text-blue-700"><Building2 size={18}/></span>}/><PanelBody><form className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-start" onSubmit={orgForm.handleSubmit((values) => updateOrg.mutate(values))}><Field label="Workspace name (required)" error={orgForm.formState.errors.name?.message}><Input {...orgForm.register("name")} minLength={2} maxLength={160} required aria-required="true"/><span className="text-xs font-normal text-slate-500">Use 2–160 characters. Leading and trailing spaces are removed.</span></Field><Field label="Workspace slug"><Input value={organization.data?.slug ?? ""} disabled readOnly/></Field><Button type="submit" className="w-full sm:mt-6 sm:w-auto" disabled={updateOrg.isPending || organization.isPending || !orgForm.formState.isDirty || !orgForm.formState.isValid}>{updateOrg.isPending ? "Saving…" : "Save changes"}</Button></form>{updateOrg.isError && <p role="alert" className="mt-3 text-sm text-red-700">{updateOrg.error instanceof ApiError ? updateOrg.error.message : "Workspace could not be updated."}</p>}{updateOrg.isSuccess && <p role="status" className="mt-3 text-sm text-emerald-700">Workspace updated.</p>}</PanelBody></Panel>}
            {visibleSection === "security" && <><SecuritySessions/>{canManageSettings && <WorkspaceAuditHistory/>}</>}
            {visibleSection === "notifications" && <NotificationPreferences/>}
            {visibleSection === "sla" && <FirstResponseSlaSettings/>}
            {visibleSection === "saved-replies" && canManageSettings && <SavedRepliesSettings organizationId={me.data?.organization_id}/>}
            {visibleSection === "team" && <div className="space-y-5">
      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1.3fr)_minmax(320px,0.8fr)]">
        <Panel><PanelHeader title="Team members" description="Active teammates and workspace roles" action={<span className="grid size-9 place-items-center rounded-xl bg-violet-50 text-violet-700"><Users size={18}/></span>}/><PanelBody>
          {members.isPending ? <div className="h-40 animate-pulse rounded-xl bg-slate-100"/> : members.isError ? <p role="alert" className="text-sm text-red-700">Unable to load team members.</p> : <div className="divide-y divide-slate-100">{members.data?.map((member) => <div key={member.id} className="flex flex-wrap items-center gap-3 py-4 first:pt-0 last:pb-0"><span className="grid size-10 shrink-0 place-items-center rounded-full bg-slate-100 text-slate-600"><UserRound size={17}/></span><div className="min-w-36 flex-1"><p className="font-semibold text-slate-900">{member.full_name}{member.id === me.data?.id && <span className="ml-2 text-xs font-normal text-slate-400">You</span>}</p><p className="mt-1 text-xs text-slate-500">{member.email}{!member.is_active && " · deactivated"}</p></div>{member.role === "owner" ? <span className="rounded-full bg-amber-50 px-3 py-1.5 text-xs font-semibold capitalize text-amber-700">Owner</span> : currentRole === "owner" || (currentRole === "admin" && member.role !== "admin") ? <Select className="min-h-9 w-32 px-2 text-xs" aria-label={`Role for ${member.full_name}`} value={member.role} disabled={updateMember.isPending} onChange={(event) => updateMember.mutate({ id: member.id, changes: { role: event.target.value } })}><option value="admin">Admin</option><option value="agent">Agent</option><option value="viewer">Viewer</option></Select> : <span className="rounded-full bg-blue-50 px-3 py-1.5 text-xs font-semibold capitalize text-blue-700">{member.role}</span>}{currentRole && ["owner", "admin"].includes(currentRole) && member.role !== "owner" && <Button variant={member.is_active ? "ghost" : "secondary"} size="sm" disabled={updateMember.isPending} onClick={() => updateMember.mutate({ id: member.id, changes: { is_active: !member.is_active } })}>{member.is_active ? "Deactivate" : "Reactivate"}</Button>}</div>)}</div>}
          {updateMember.isError && <p role="alert" className="mt-4 text-sm text-red-700">{updateMember.error instanceof ApiError ? updateMember.error.message : "Member could not be updated."}</p>}
        </PanelBody></Panel>
        <Panel><PanelHeader title="Invite a teammate" description="Create a one-time link to share directly." action={<span className="grid size-9 place-items-center rounded-xl bg-emerald-50 text-emerald-700"><MailPlus size={18}/></span>}/><PanelBody>
          <form className="space-y-4" onSubmit={teamForm.handleSubmit((values) => invite.mutate(values))}><Field label="Work email" error={teamForm.formState.errors.email?.message}><Input type="email" autoComplete="email" {...teamForm.register("email")}/></Field><Field label="Role"><Select {...teamForm.register("role")}><option value="agent">Agent</option><option value="viewer">Viewer</option>{canGrantAdmin && <option value="admin">Admin</option>}</Select></Field>{invite.isError && <p role="alert" className="text-sm text-red-700">{invite.error instanceof ApiError ? invite.error.message : "Invitation could not be created."}</p>}<Button type="submit" disabled={invite.isPending}>{invite.isPending ? "Creating link…" : "Create invite link"}</Button></form>
          {inviteLink && <div className="mt-5 rounded-xl border border-emerald-200 bg-emerald-50 p-4"><p className="text-sm font-semibold text-emerald-900">Invite ready to share</p><p className="mt-1 break-all text-xs text-emerald-800">{inviteLink}</p><Button variant="secondary" size="sm" className="mt-3" onClick={() => navigator.clipboard.writeText(inviteLink)}><Copy size={14}/> Copy link</Button><p className="mt-2 text-xs text-emerald-800">This link expires in {Math.ceil(Number(process.env.NEXT_PUBLIC_INVITE_HOURS ?? 72))} hours and works once.</p></div>}
          <div className="mt-6 border-t border-slate-100 pt-5"><h3 className="flex items-center gap-2 text-sm font-semibold"><ShieldCheck size={16} className="text-slate-400"/>Pending invitations</h3><div className="mt-3 space-y-2">{invitations.isPending ? <p role="status" className="text-sm text-slate-400">Loading invitations…</p> : invitations.isError ? <p role="alert" className="text-sm text-red-700">Pending invitations could not be loaded.</p> : pendingInvitations.length ? pendingInvitations.map((row) => <div key={row.id} className="flex items-center justify-between gap-2 rounded-xl bg-slate-50 p-3"><div className="min-w-0"><p className="truncate text-sm font-medium">{row.email}</p><p className="text-xs capitalize text-slate-500">{row.role} · expires {formatDate(row.expires_at)}</p></div><Button size="sm" variant="ghost" onClick={() => revokeInvite.mutate(row.id)}>Revoke</Button></div>) : <p className="rounded-lg bg-slate-50 p-3 text-xs leading-5 text-slate-600">No invitations are waiting for a response. Create an invite link above to add a teammate.</p>}</div></div>
        </PanelBody></Panel>
      </div>
      <p className="text-xs text-slate-500">Admins can invite Agents and Viewers. Only Owners can invite or grant Admin access.</p>
      <TeamRoutingSettings/>
            </div>}
            {visibleSection === "recommendations" && <RecommendationSettingsCard/>}
            {visibleSection === "widget" && <section aria-label="Storefront chat widget"><StorefrontWidgetCard/></section>}
            {visibleSection === "shopify" && <section aria-label="Integrations" className="space-y-5"><ProviderOverview/><ShopifyIntegrationCard/></section>}
          </main>
      </section>
    </div>
  );
}

function sectionTitle(section: SettingsSection) {
  return { general: "General", appearance: "Appearance", team: "Team & roles", sla: "Inbox & SLAs", "saved-replies": "Saved replies", security: "Security", notifications: "Notifications", recommendations: "Recommendations", widget: "Chat widget", shopify: "Integrations" }[section];
}

function sectionDescription(section: SettingsSection) {
  return {
    general: "Manage your workspace details and preferences.",
    appearance: "Adjust typography density for navigation, tables, and workspace content.",
    team: "Invite teammates, manage workspace roles, and organize ticket routing teams.",
    sla: "Set first-response targets for each ticket priority and see deadline status in the Inbox.",
    "saved-replies": "Manage reusable responses your team can insert into the Inbox composer.",
    security: "Review sign-in sessions and, for workspace admins, recent security-relevant activity.",
    notifications: "Choose which workspace events appear in your notification feed and email.",
    recommendations: "Control how the AI assistant recommends products from your catalog.",
    widget: "Configure the storefront chat experience and its allowed origins.",
    shopify: "Connect and manage your Shopify store integration.",
  }[section];
}

function Field({ label, error, children }: { label: string; error?: string; children: React.ReactNode }) {
  return <FormField label={label} error={error}>{children}</FormField>;
}
