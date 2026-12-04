"use client"

import {
  HeadphonesIcon,
  LayoutDashboardIcon,
  SparklesIcon,
} from "lucide-react"
import Link from "next/link"

import { useI18n } from "@/i18n/provider"
import { cn } from "@/lib/utils"

export type WorkspaceKey = "dashboard" | "workbench"

export type WorkspaceOption = {
  key: WorkspaceKey
  href: string
  labelKey: string
  icon: typeof LayoutDashboardIcon
}

export const workspaceOptions: WorkspaceOption[] = [
  {
    key: "dashboard",
    href: "/dashboard",
    labelKey: "workspace.dashboard",
    icon: LayoutDashboardIcon,
  },
  {
    key: "workbench",
    href: "/workbench",
    labelKey: "workspace.workbench",
    icon: HeadphonesIcon,
  },
]

type WorkspaceSwitcherProps = {
  currentWorkspace: WorkspaceKey
  variant?: "header" | "sidebar" | "rail"
  className?: string
}

export function BrandMark({
  collapsed = false,
  compact = false,
  href = "/dashboard",
}: {
  collapsed?: boolean
  compact?: boolean
  href?: string
}) {
  return (
    <Link
      href={href}
      className={cn(
        "group flex items-center gap-2.5 rounded-xl transition-colors",
        compact ? "justify-center p-1" : "px-2 py-1.5 hover:bg-sidebar-accent/70",
        "group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:px-0"
      )}
      aria-label="栖光生活 LUMIHOME"
    >
      <div
        className={cn(
          "flex shrink-0 items-center justify-center rounded-xl bg-primary text-primary-foreground shadow-xs ring-1 ring-primary/25 transition-transform group-hover:scale-[1.03]",
          compact ? "size-9" : "size-8"
        )}
      >
        <SparklesIcon className={compact ? "size-4" : "size-4"} />
      </div>
      {!compact && !collapsed ? (
        <div className="grid min-w-0 flex-1 text-left leading-tight group-data-[collapsible=icon]:hidden">
          <div className="flex items-center gap-1.5">
            <span className="truncate text-sm font-semibold tracking-tight text-foreground">
              栖光生活
            </span>
            <span className="rounded bg-primary/15 px-1.5 py-0.5 text-[10px] font-semibold tracking-wider text-primary dark:text-accent-foreground">
              AI
            </span>
          </div>
          <span className="truncate text-[11px] tracking-wide text-muted-foreground">
            LUMIHOME 客服中枢
          </span>
        </div>
      ) : null}
    </Link>
  )
}

/**
 * 统一顶栏工作区切换胶囊：
 * 轻盈暖石底槽 + 洁白浮起选中态 + 暖琥珀金图标高亮，
 * 在「管理后台」与「客服工作台」保持完全一致的位置和尺寸。
 */
export function WorkspaceSwitcher({
  currentWorkspace,
  variant = "header",
  className,
}: WorkspaceSwitcherProps) {
  const t = useI18n()

  if (variant === "rail") {
    return <BrandMark compact href="/workbench" />
  }

  if (variant === "sidebar") {
    return <BrandMark href="/dashboard" />
  }

  return (
    <nav
      aria-label={t("workspace.switchWorkspace")}
      className={cn(
        "inline-flex items-center gap-1 rounded-full border border-border/80 bg-muted/75 p-1 shadow-2xs",
        className
      )}
    >
      {workspaceOptions.map((item) => {
        const Icon = item.icon
        const active = item.key === currentWorkspace
        return (
          <Link
            key={item.key}
            href={item.href}
            aria-current={active ? "page" : undefined}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full px-3.5 py-1 text-xs font-medium transition-all duration-150",
              active
                ? "bg-card text-foreground shadow-xs ring-1 ring-border/75"
                : "text-muted-foreground hover:text-foreground"
            )}
          >
            <Icon
              className={cn(
                "size-3.5 shrink-0 transition-colors",
                active ? "text-primary" : "text-muted-foreground/80"
              )}
            />
            <span className="whitespace-nowrap">{t(item.labelKey)}</span>
          </Link>
        )
      })}
    </nav>
  )
}
