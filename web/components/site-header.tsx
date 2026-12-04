"use client"

import { ArrowUpRightIcon, StoreIcon } from "lucide-react"
import Link from "next/link"
import { usePathname } from "next/navigation"
import { useEffect, useRef } from "react"

import { PaletteToggle } from "@/components/palette-toggle"
import { RealtimeConnectionStatus } from "@/components/realtime-connection-status"
import { ThemeToggle } from "@/components/theme-toggle"
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbList,
  BreadcrumbPage,
} from "@/components/ui/breadcrumb"
import { Separator } from "@/components/ui/separator"
import { SidebarTrigger, useSidebar } from "@/components/ui/sidebar"
import { WorkspaceSwitcher } from "@/components/workspace-switcher"
import { useI18n } from "@/i18n/provider"
import { getPageTitleKey } from "@/lib/navigation"
import { useAgentConversationsStore } from "@/lib/stores/agent-conversations"

const SIDEBAR_STORAGE_KEY = "dashboard_sidebar_open"

export function SiteHeader() {
  const t = useI18n()
  const pathname = usePathname()
  const { open, setOpen, isMobile } = useSidebar()
  const pageTitle = t(getPageTitleKey(pathname))
  const realtimeStatus = useAgentConversationsStore((state) => state.realtimeStatus)
  const hasRestoredRef = useRef(false)
  const showConversationRealtime =
    pathname === "/conversations" ||
    pathname.startsWith("/conversations/") ||
    pathname.startsWith("/dashboard/conversations")

  useEffect(() => {
    if (hasRestoredRef.current || isMobile) {
      return
    }

    hasRestoredRef.current = true
    const storedValue = window.localStorage.getItem(SIDEBAR_STORAGE_KEY)
    if (storedValue === null) {
      return
    }

    setOpen(storedValue === "true")
  }, [isMobile, setOpen])

  useEffect(() => {
    if (!hasRestoredRef.current || isMobile) {
      return
    }

    window.localStorage.setItem(SIDEBAR_STORAGE_KEY, String(open))
  }, [isMobile, open])

  return (
    <header className="sticky top-0 z-20 flex h-(--header-height) shrink-0 items-center border-b border-border/80 bg-background/85 backdrop-blur-md transition-[width,height] ease-linear">
      <div className="relative flex w-full items-center justify-between gap-3 px-4 lg:px-6">
        {/* 左侧：折叠键 + 页面标题 */}
        <div className="flex min-w-0 items-center gap-2.5">
          <SidebarTrigger className="-ml-1 text-muted-foreground hover:text-foreground" />
          <Separator orientation="vertical" className="mx-1 h-4 data-vertical:self-auto" />
          <div className="min-w-0">
            <Breadcrumb>
              <BreadcrumbList>
                <BreadcrumbItem>
                  <div className="flex items-center gap-2.5">
                    <BreadcrumbPage className="truncate text-sm font-semibold tracking-tight text-foreground">
                      {pageTitle}
                    </BreadcrumbPage>
                    {showConversationRealtime ? (
                      <RealtimeConnectionStatus status={realtimeStatus} compact />
                    ) : null}
                  </div>
                </BreadcrumbItem>
              </BreadcrumbList>
            </Breadcrumb>
          </div>
        </div>

        {/* 中央：统一的工作区切换胶囊（桌面端视觉居中） */}
        <div className="hidden md:flex md:items-center md:justify-center lg:absolute lg:left-1/2 lg:-translate-x-1/2">
          <WorkspaceSwitcher currentWorkspace="dashboard" variant="header" />
        </div>

        {/* 右侧：演示商城外链 + 外观开关 */}
        <div className="flex shrink-0 items-center justify-end gap-2">
          <div className="md:hidden">
            <WorkspaceSwitcher currentWorkspace="dashboard" variant="header" />
          </div>
          <Link
            href="/support/demo?channelId=web-presale"
            target="_blank"
            rel="noreferrer"
            className="hidden items-center gap-1.5 rounded-full border border-border bg-card px-3 py-1.5 text-xs font-medium text-foreground shadow-2xs transition hover:border-primary/40 hover:bg-accent sm:inline-flex"
          >
            <StoreIcon className="size-3.5 text-primary" />
            <span>演示商城</span>
            <ArrowUpRightIcon className="size-3 text-muted-foreground" />
          </Link>
          <Separator orientation="vertical" className="mx-0.5 hidden h-4 sm:block" />
          <PaletteToggle />
          <ThemeToggle />
        </div>
      </div>
    </header>
  )
}
