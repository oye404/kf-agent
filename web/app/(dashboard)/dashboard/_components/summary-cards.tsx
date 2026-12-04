"use client"

import {
  ArrowUpRightIcon,
  BotMessageSquareIcon,
  CircleDashedIcon,
  HeadsetIcon,
  SparklesIcon,
  WavesIcon,
} from "lucide-react"
import Link from "next/link"

import { useI18n } from "@/i18n/provider"
import type { DashboardOverview } from "@/lib/api/dashboard"
import { cn } from "@/lib/utils"

type SummaryCardsProps = {
  summary: DashboardOverview["summary"]
}

function toPercentage(raw: number) {
  if (!Number.isFinite(raw) || raw <= 0) {
    return 0
  }
  return raw <= 1 ? raw * 100 : raw
}

export function SummaryCards({ summary }: SummaryCardsProps) {
  const t = useI18n()
  const aiRatePct = toPercentage(Number(summary.aiServiceRate))

  const cards = [
    {
      key: "aiServiceRate",
      title: t("dashboardHome.summaryAiServiceRate"),
      description: t("dashboardHome.summaryAiServiceRateDescription"),
      value: `${aiRatePct.toFixed(1)}%`,
      link: "/dashboard/ai-agents",
      icon: SparklesIcon,
      featured: true,
      progress: Math.min(aiRatePct, 100),
    },
    {
      key: "todayNewConversations",
      title: t("dashboardHome.summaryTodayNewConversations"),
      description: t("dashboardHome.summaryTodayNewConversationsDescription"),
      value: Number(summary.todayNewConversations).toLocaleString(),
      link: "/dashboard/conversation-monitor",
      icon: BotMessageSquareIcon,
      featured: false,
    },
    {
      key: "processingConversations",
      title: t("dashboardHome.summaryProcessingConversations"),
      description: t("dashboardHome.summaryProcessingConversationsDescription"),
      value: Number(summary.processingConversations).toLocaleString(),
      link: "/dashboard/conversation-monitor",
      icon: WavesIcon,
      featured: false,
    },
    {
      key: "pendingDispatchConversations",
      title: t("dashboardHome.summaryPendingDispatchConversations"),
      description: t("dashboardHome.summaryPendingDispatchConversationsDescription"),
      value: Number(summary.pendingDispatchConversations).toLocaleString(),
      link: "/dashboard/conversation-monitor",
      icon: CircleDashedIcon,
      featured: false,
      highlightWarn: Number(summary.pendingDispatchConversations) > 0,
    },
    {
      key: "onlineAgents",
      title: t("dashboardHome.summaryOnlineAgents"),
      description: t("dashboardHome.summaryOnlineAgentsDescription"),
      value: Number(summary.onlineAgents).toLocaleString(),
      link: "/dashboard/agents",
      icon: HeadsetIcon,
      featured: false,
    },
  ]

  return (
    <div className="grid gap-3.5 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-5">
      {cards.map((item) => {
        const Icon = item.icon
        return (
          <Link key={item.key} href={item.link} className="group block">
            <div
              className={cn(
                "relative flex h-full flex-col justify-between overflow-hidden rounded-2xl border p-5 transition duration-200 hover:-translate-y-0.5 hover:shadow-md hover:shadow-stone-950/5",
                item.featured
                  ? "border-primary/35 bg-gradient-to-br from-primary/10 via-card to-card text-card-foreground hover:border-primary/55 dark:border-primary/40 dark:from-primary/20 dark:via-card dark:to-card"
                  : "border-border/80 bg-card text-card-foreground hover:border-primary/40"
              )}
            >
              {item.featured ? (
                <div
                  aria-hidden
                  className="pointer-events-none absolute -top-10 -right-10 size-28 rounded-full bg-primary/20 blur-2xl"
                />
              ) : null}

              <div className="relative flex items-start justify-between gap-3">
                <div className="min-w-0 space-y-1">
                  <div
                    className={cn(
                      "text-xs font-medium",
                      item.featured
                        ? "text-primary dark:text-accent-foreground"
                        : "text-muted-foreground"
                    )}
                  >
                    {item.title}
                  </div>
                  <div className="text-3xl font-semibold tracking-tight tabular-nums">
                    {item.value}
                  </div>
                </div>
                <div
                  className={cn(
                    "flex size-9 shrink-0 items-center justify-center rounded-xl",
                    item.featured
                      ? "bg-primary/15 text-primary dark:bg-primary/20 dark:text-accent-foreground"
                      : item.highlightWarn
                        ? "bg-amber-500/12 text-amber-700 dark:text-amber-400"
                        : "bg-muted text-muted-foreground group-hover:bg-accent group-hover:text-primary"
                  )}
                >
                  <Icon className="size-4" />
                </div>
              </div>

              <div className="relative mt-4 space-y-2">
                {typeof item.progress === "number" ? (
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-primary/15 dark:bg-white/15">
                    <div
                      className="h-full rounded-full bg-gradient-to-r from-primary to-ring transition-all"
                      style={{ width: `${item.progress}%` }}
                    />
                  </div>
                ) : null}
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-xs text-muted-foreground">
                    {item.description}
                  </span>
                  <ArrowUpRightIcon
                    className={cn(
                      "size-3.5 shrink-0 transition group-hover:translate-x-0.5 group-hover:-translate-y-0.5",
                      item.featured
                        ? "text-primary/80 dark:text-accent-foreground/80"
                        : "text-muted-foreground/60 group-hover:text-primary"
                    )}
                  />
                </div>
              </div>
            </div>
          </Link>
        )
      })}
    </div>
  )
}
