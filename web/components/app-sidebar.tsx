"use client"

import { ArrowUpRightIcon, StoreIcon } from "lucide-react"
import Link from "next/link"
import type { ComponentProps } from "react"
import { useMemo } from "react"

import { useAuth } from "@/components/auth-provider"
import { NavMain } from "@/components/nav-main"
import { NavSecondary } from "@/components/nav-secondary"
import { NavUser } from "@/components/nav-user"
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuItem,
} from "@/components/ui/sidebar"
import { WorkspaceSwitcher } from "@/components/workspace-switcher"
import { useI18n } from "@/i18n/provider"
import {
  filterDashboardNavForSession,
  filterDashboardSecondaryNavForSession,
} from "@/lib/navigation"

export function AppSidebar({ ...props }: ComponentProps<typeof Sidebar>) {
  const t = useI18n()
  const { session } = useAuth()
  const navSections = useMemo(
    () => filterDashboardNavForSession(session?.permissions, session?.roles),
    [session?.permissions, session?.roles]
  )
  const secondaryNavItems = useMemo(
    () => filterDashboardSecondaryNavForSession(session?.permissions, session?.roles),
    [session?.permissions, session?.roles]
  )
  const user = {
    name: session?.user.nickname || session?.user.username || t("common.notSignedIn"),
    email: session?.user.username || t("common.guest"),
    avatar: session?.user.avatar || "",
  }

  return (
    <Sidebar collapsible="icon" {...props}>
      <SidebarHeader className="border-b border-sidebar-border/80 pb-3 pt-3">
        <SidebarMenu>
          <SidebarMenuItem>
            <WorkspaceSwitcher
              currentWorkspace="dashboard"
              variant="sidebar"
            />
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>

      <SidebarContent className="pt-2">
        {navSections.map((section) => (
          <NavMain
            key={section.titleKey}
            icon={section.icon}
            sectionKey={section.titleKey}
            title={t(section.titleKey)}
            items={section.items.map((item) => ({
              ...item,
              title: t(item.titleKey),
            }))}
          />
        ))}
        {secondaryNavItems.length > 0 ? (
          <NavSecondary items={secondaryNavItems} className="mt-auto" />
        ) : null}
      </SidebarContent>

      <SidebarFooter className="gap-2 border-t border-sidebar-border/80 pt-3">
        <Link
          href="/support/demo?channelId=web-presale"
          target="_blank"
          rel="noreferrer"
          className="group flex items-center justify-between gap-2 rounded-xl border border-primary/25 bg-gradient-to-br from-primary/10 via-card to-card px-3 py-2.5 text-left transition hover:border-primary/50 hover:shadow-xs group-data-[collapsible=icon]:hidden"
        >
          <div className="flex min-w-0 items-center gap-2.5">
            <div className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary/15 text-primary dark:bg-primary/20 dark:text-accent-foreground">
              <StoreIcon className="size-4" />
            </div>
            <div className="min-w-0">
              <div className="truncate text-xs font-semibold text-foreground">
                栖光生活演示商城
              </div>
              <div className="truncate text-[11px] text-muted-foreground">
                实时体验访客端 AI 浮窗
              </div>
            </div>
          </div>
          <ArrowUpRightIcon className="size-3.5 shrink-0 text-muted-foreground transition group-hover:translate-x-0.5 group-hover:-translate-y-0.5 group-hover:text-primary" />
        </Link>

        <NavUser user={user} />
      </SidebarFooter>
    </Sidebar>
  )
}
