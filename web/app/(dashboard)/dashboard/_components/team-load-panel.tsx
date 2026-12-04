"use client"

import { UsersIcon } from "lucide-react"

import { Badge } from "@/components/ui/badge"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { useI18n } from "@/i18n/provider"
import type { DashboardOverview } from "@/lib/api/dashboard"

type TeamLoadPanelProps = {
  agentStats: DashboardOverview["agentStats"]
}

function toPercentage(raw: number) {
  if (!Number.isFinite(raw) || raw <= 0) {
    return 0
  }
  return raw <= 1 ? raw * 100 : raw
}

function getLoadTone(loadPct: number) {
  if (loadPct >= 85) {
    return "bg-rose-500"
  }
  if (loadPct >= 60) {
    return "bg-amber-500"
  }
  return "bg-emerald-500"
}

export function TeamLoadPanel({ agentStats }: TeamLoadPanelProps) {
  const t = useI18n()

  return (
    <Card className="rounded-2xl border-border/80 shadow-2xs">
      <CardHeader className="pb-3">
        <div className="flex items-start justify-between gap-3">
          <div>
            <CardTitle className="flex items-center gap-2 text-base font-semibold">
              <UsersIcon className="size-4 text-primary" />
              {t("dashboardHome.teamLoad")}
            </CardTitle>
            <CardDescription className="mt-0.5 text-xs">
              {t("dashboardHome.teamLoadDescription", {
                online: agentStats.onlineAgents,
                busy: agentStats.busyAgents,
                offline: agentStats.offlineAgents,
              })}
            </CardDescription>
          </div>
          <div className="flex items-center gap-1.5 text-xs">
            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/12 px-2.5 py-0.5 font-medium text-emerald-700 dark:text-emerald-300">
              <span className="size-1.5 rounded-full bg-emerald-500" />
              {agentStats.teamLoads.length} 个客服组
            </span>
          </div>
        </div>
      </CardHeader>

      <CardContent className="divide-y divide-border/70 pt-0">
        {agentStats.teamLoads.length === 0 ? (
          <div className="rounded-xl border border-dashed px-4 py-8 text-center text-sm text-muted-foreground">
            {t("dashboardHome.noTeamData")}
          </div>
        ) : (
          agentStats.teamLoads.map((item) => {
            const loadPct = toPercentage(item.loadRate)
            return (
              <div key={item.teamId} className="py-4 first:pt-2 last:pb-1">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-semibold text-foreground">
                      {item.teamName}
                    </span>
                    {item.hasScheduleNow ? (
                      <Badge
                        variant="secondary"
                        className="rounded-full bg-emerald-500/10 text-[11px] font-medium text-emerald-700 dark:text-emerald-300"
                      >
                        {t("dashboardHome.scheduled")}
                      </Badge>
                    ) : (
                      <Badge variant="outline" className="rounded-full text-[11px]">
                        {t("dashboardHome.notScheduled")}
                      </Badge>
                    )}
                  </div>

                  <div className="flex items-baseline gap-2 tabular-nums">
                    <span className="text-lg font-semibold text-foreground">
                      {loadPct.toFixed(1)}%
                    </span>
                    <span className="text-xs text-muted-foreground">
                      ({item.processingConversations}/{item.maxConcurrentCapacity || 0})
                    </span>
                  </div>
                </div>

                <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-muted">
                  <div
                    className={`h-full rounded-full transition-all ${getLoadTone(loadPct)}`}
                    style={{ width: `${Math.max(Math.min(loadPct, 100), item.processingConversations > 0 ? 4 : 0)}%` }}
                  />
                </div>

                <div className="mt-2.5 flex flex-wrap items-center justify-between gap-x-4 gap-y-1 text-xs text-muted-foreground">
                  <span>
                    坐席 {item.totalAgents} 人 · 在线 {item.onlineAgents} · 忙碌 {item.busyAgents}
                  </span>
                  <div className="flex items-center gap-3 tabular-nums">
                    <span>
                      {t("dashboardHome.waiting")}{" "}
                      <strong className="font-semibold text-foreground">
                        {item.waitingConversations}
                      </strong>
                    </span>
                    <span>
                      {t("dashboardHome.processing")}{" "}
                      <strong className="font-semibold text-foreground">
                        {item.processingConversations}
                      </strong>
                    </span>
                    <span>
                      {t("dashboardHome.capacity")}{" "}
                      <strong className="font-semibold text-foreground">
                        {item.maxConcurrentCapacity}
                      </strong>
                    </span>
                  </div>
                </div>
              </div>
            )
          })
        )}
      </CardContent>
    </Card>
  )
}
