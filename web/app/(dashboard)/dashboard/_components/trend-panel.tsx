"use client"

import { Area, AreaChart, CartesianGrid, XAxis, YAxis } from "recharts"

import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import {
  ChartContainer,
  ChartTooltip,
  ChartTooltipContent,
  type ChartConfig,
} from "@/components/ui/chart"
import { useI18n } from "@/i18n/provider"
import type { DashboardStatusDistributionItem, DashboardTrendItem } from "@/lib/api/dashboard"

type TrendPanelProps = {
  title: string
  description: string
  trend: DashboardTrendItem[]
  distribution: DashboardStatusDistributionItem[]
}

const STATUS_TONE: Record<number, { bar: string; dot: string }> = {
  1: { bar: "bg-amber-500", dot: "bg-amber-500" },
  2: { bar: "bg-sky-500", dot: "bg-sky-500" },
  3: { bar: "bg-emerald-500", dot: "bg-emerald-500" },
  4: { bar: "bg-stone-500 dark:bg-stone-400", dot: "bg-stone-500 dark:bg-stone-400" },
}

function formatShortDate(raw: string) {
  if (!raw || raw.length < 10) {
    return raw
  }
  return raw.slice(5)
}

export function TrendPanel({
  title,
  description,
  trend,
  distribution,
}: TrendPanelProps) {
  const t = useI18n()
  const trendConfig = {
    newCount: {
      label: t("dashboardHome.chartNew"),
      color: "var(--chart-1)",
    },
    closedCount: {
      label: t("dashboardHome.chartClosed"),
      color: "var(--chart-2)",
    },
  } satisfies ChartConfig

  const totalConversations = distribution.reduce((acc, item) => acc + Number(item.count || 0), 0)
  const totalNewInRange = trend.reduce((acc, item) => acc + Number(item.newCount || 0), 0)
  const totalClosedInRange = trend.reduce((acc, item) => acc + Number(item.closedCount || 0), 0)

  const localizedDistribution = distribution.map((item) => {
    const count = Number(item.count || 0)
    const pct = totalConversations > 0 ? (count / totalConversations) * 100 : 0
    return {
      ...item,
      count,
      pct,
      label: getStatusLabel(item.status, item.label, t),
    }
  })

  return (
    <div className="grid gap-4 xl:grid-cols-[1.55fr_0.85fr]">
      <Card className="rounded-2xl border-border/80 shadow-2xs">
        <CardHeader className="flex flex-col gap-3 pb-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle className="text-base font-semibold">{title}</CardTitle>
            <CardDescription className="mt-0.5 text-xs">{description}</CardDescription>
          </div>
          <div className="flex items-center gap-4 text-xs">
            <div className="flex items-center gap-1.5">
              <span className="size-2.5 rounded-full bg-[var(--chart-1)]" />
              <span className="text-muted-foreground">{t("dashboardHome.chartNew")}</span>
              <span className="font-semibold tabular-nums text-foreground">{totalNewInRange}</span>
            </div>
            <div className="flex items-center gap-1.5">
              <span className="size-2.5 rounded-full bg-[var(--chart-2)]" />
              <span className="text-muted-foreground">{t("dashboardHome.chartClosed")}</span>
              <span className="font-semibold tabular-nums text-foreground">{totalClosedInRange}</span>
            </div>
          </div>
        </CardHeader>
        <CardContent className="pt-2">
          <ChartContainer config={trendConfig} className="h-72 w-full">
            <AreaChart data={trend} margin={{ left: -12, right: 8, top: 8, bottom: 0 }}>
              <defs>
                <linearGradient id="fillNewCount" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="var(--color-newCount)" stopOpacity={0.32} />
                  <stop offset="95%" stopColor="var(--color-newCount)" stopOpacity={0.02} />
                </linearGradient>
                <linearGradient id="fillClosedCount" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="var(--color-closedCount)" stopOpacity={0.24} />
                  <stop offset="95%" stopColor="var(--color-closedCount)" stopOpacity={0.01} />
                </linearGradient>
              </defs>
              <CartesianGrid vertical={false} strokeDasharray="3 3" className="stroke-border/70" />
              <XAxis
                dataKey="date"
                tickFormatter={formatShortDate}
                tickLine={false}
                axisLine={false}
                tickMargin={10}
              />
              <YAxis allowDecimals={false} tickLine={false} axisLine={false} width={36} />
              <ChartTooltip content={<ChartTooltipContent />} />
              <Area
                type="monotone"
                dataKey="newCount"
                stroke="var(--color-newCount)"
                fill="url(#fillNewCount)"
                strokeWidth={2.25}
              />
              <Area
                type="monotone"
                dataKey="closedCount"
                stroke="var(--color-closedCount)"
                fill="url(#fillClosedCount)"
                strokeWidth={2}
              />
            </AreaChart>
          </ChartContainer>
        </CardContent>
      </Card>

      <Card className="flex flex-col rounded-2xl border-border/80 shadow-2xs">
        <CardHeader className="pb-3">
          <div className="flex items-start justify-between gap-2">
            <div>
              <CardTitle className="text-base font-semibold">
                {t("dashboardHome.statusDistribution")}
              </CardTitle>
              <CardDescription className="mt-0.5 text-xs">
                {t("dashboardHome.statusDistributionDescription")}
              </CardDescription>
            </div>
            <div className="text-right">
              <div className="text-2xl font-semibold tracking-tight tabular-nums">
                {totalConversations}
              </div>
              <div className="text-[11px] text-muted-foreground">累计会话</div>
            </div>
          </div>
        </CardHeader>
        <CardContent className="flex flex-1 flex-col justify-center gap-5 pt-2">
          {/* 顶部组合占比条 */}
          <div className="flex h-2.5 w-full overflow-hidden rounded-full bg-muted">
            {localizedDistribution.map((item) => {
              const tone = STATUS_TONE[item.status] ?? STATUS_TONE[4]
              if (item.pct <= 0) {
                return null
              }
              return (
                <div
                  key={item.status}
                  className={tone.bar}
                  style={{ width: `${item.pct}%` }}
                  title={`${item.label}: ${item.count}`}
                />
              )
            })}
          </div>

          {/* 逐项明细进度条 */}
          <div className="space-y-4">
            {localizedDistribution.map((item) => {
              const tone = STATUS_TONE[item.status] ?? STATUS_TONE[4]
              return (
                <div key={item.status} className="space-y-1.5">
                  <div className="flex items-center justify-between text-xs">
                    <div className="flex items-center gap-2 font-medium text-foreground">
                      <span className={`size-2 rounded-full ${tone.dot}`} />
                      <span>{item.label}</span>
                    </div>
                    <div className="flex items-center gap-2 tabular-nums">
                      <span className="font-semibold text-foreground">{item.count}</span>
                      <span className="w-11 text-right text-muted-foreground">
                        {item.pct.toFixed(1)}%
                      </span>
                    </div>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted/90">
                    <div
                      className={`h-full rounded-full transition-all ${tone.bar}`}
                      style={{ width: `${Math.max(item.pct, item.count > 0 ? 3 : 0)}%` }}
                    />
                  </div>
                </div>
              )
            })}
          </div>
        </CardContent>
      </Card>
    </div>
  )
}

function getStatusLabel(
  status: number,
  fallback: string,
  t: (key: string) => string
) {
  switch (status) {
    case 1:
      return t("dashboardHome.statusAiServing")
    case 2:
      return t("dashboardHome.statusPending")
    case 3:
      return t("dashboardHome.statusActive")
    case 4:
      return t("dashboardHome.statusClosed")
    default:
      return fallback
  }
}
