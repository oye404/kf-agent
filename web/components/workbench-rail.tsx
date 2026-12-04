"use client"

import { LayoutDashboardIcon, MessagesSquareIcon, TicketCheckIcon } from "lucide-react"
import Link from "next/link"
import { usePathname } from "next/navigation"

import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip"
import { BrandMark } from "@/components/workspace-switcher"
import { useI18n } from "@/i18n/provider"
import { cn } from "@/lib/utils"

const workbenchRailItems = [
  {
    key: "conversations",
    titleKey: "nav.conversations",
    href: "/workbench",
    icon: MessagesSquareIcon,
  },
  {
    key: "tickets",
    titleKey: "nav.tickets",
    href: "/workbench/tickets",
    icon: TicketCheckIcon,
  },
]

function normalizePath(path: string | null | undefined) {
  if (!path) {
    return ""
  }
  return path.length > 1 ? path.replace(/\/+$/, "") : path
}

export function WorkbenchRail() {
  const t = useI18n()
  const pathname = usePathname()
  const currentPath = normalizePath(pathname)

  return (
    <aside className="flex h-svh w-16 shrink-0 flex-col items-center border-r border-sidebar-border/80 bg-sidebar px-2 py-3 text-sidebar-foreground">
      {/* 顶部纯净品牌标识 */}
      <div className="mb-4 flex w-full justify-center border-b border-sidebar-border/80 pb-3">
        <BrandMark compact href="/workbench" />
      </div>

      {/* 工作台核心导航：会话 / 工单 */}
      <nav className="flex w-full flex-col items-center gap-2">
        {workbenchRailItems.map((item) => {
          const Icon = item.icon
          const itemPath = normalizePath(item.href)
          const isActive =
            item.key === "conversations"
              ? currentPath === "/workbench"
              : currentPath === itemPath || currentPath.startsWith(`${itemPath}/`)
          const title = t(item.titleKey)

          return (
            <Tooltip key={item.key}>
              <TooltipTrigger
                render={
                  <Link
                    href={item.href}
                    aria-label={title}
                    aria-current={isActive ? "page" : undefined}
                    className={cn(
                      "flex size-10 items-center justify-center rounded-xl transition-all",
                      isActive
                        ? "bg-card text-primary shadow-xs ring-1 ring-border/80"
                        : "text-sidebar-foreground/65 hover:bg-sidebar-accent hover:text-sidebar-foreground"
                    )}
                  />
                }
              >
                <Icon className="size-4" />
                <span className="sr-only">{title}</span>
              </TooltipTrigger>
              <TooltipContent side="right" align="center">
                {title}
              </TooltipContent>
            </Tooltip>
          )
        })}
      </nav>

      {/* 底部：返回管理后台快捷图标 */}
      <div className="mt-auto border-t border-sidebar-border/80 pt-3">
        <Tooltip>
          <TooltipTrigger
            render={
              <Link
                href="/dashboard"
                aria-label={t("workspace.dashboard")}
                className="flex size-10 items-center justify-center rounded-xl text-sidebar-foreground/60 transition-colors hover:bg-sidebar-accent hover:text-sidebar-foreground"
              />
            }
          >
            <LayoutDashboardIcon className="size-4" />
            <span className="sr-only">{t("workspace.dashboard")}</span>
          </TooltipTrigger>
          <TooltipContent side="right" align="center">
            {t("workspace.dashboard")}
          </TooltipContent>
        </Tooltip>
      </div>
    </aside>
  )
}
