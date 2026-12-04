"use client"

import {
  ArrowUpRightIcon,
  BotIcon,
  BookOpenIcon,
  CompassIcon,
  HeadphonesIcon,
  RadioIcon,
  RefreshCwIcon,
  SparklesIcon,
  StoreIcon,
} from "lucide-react"
import Link from "next/link"
import { useCallback, useEffect, useState } from "react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"
import { useI18n } from "@/i18n/provider"
import {
  fetchDashboardOverview,
  type DashboardOverview,
  type DashboardRange,
} from "@/lib/api/dashboard"
import { cn } from "@/lib/utils"
import { AlertList } from "./alert-list"
import { SummaryCards } from "./summary-cards"
import { TeamLoadPanel } from "./team-load-panel"
import { TrendPanel } from "./trend-panel"

function toPercentage(raw: number) {
  if (!Number.isFinite(raw) || raw <= 0) {
    return 0
  }
  return raw <= 1 ? raw * 100 : raw
}

function LoadingState() {
  return (
    <div className="space-y-4">
      <div className="grid gap-3.5 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-5">
        {Array.from({ length: 5 }).map((_, index) => (
          <Card key={index} className="rounded-2xl border-border/80 shadow-none">
            <CardContent className="space-y-3 p-5">
              <Skeleton className="h-3.5 w-24" />
              <Skeleton className="h-8 w-20" />
              <Skeleton className="h-3.5 w-full" />
            </CardContent>
          </Card>
        ))}
      </div>
      <div className="grid gap-4 xl:grid-cols-[1.55fr_0.85fr]">
        <Skeleton className="h-88 w-full rounded-2xl" />
        <Skeleton className="h-88 w-full rounded-2xl" />
      </div>
    </div>
  )
}

export function DashboardHome() {
  const t = useI18n()
  const [range, setRange] = useState<DashboardRange>("7d")
  const [data, setData] = useState<DashboardOverview | null>(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)

  const loadData = useCallback(
    async (nextRange: DashboardRange, showRefreshing = false) => {
      if (showRefreshing) {
        setRefreshing(true)
      } else {
        setLoading(true)
      }
      try {
        const result = await fetchDashboardOverview(nextRange)
        setData(result)
      } catch (error) {
        toast.error(error instanceof Error ? error.message : t("dashboardHome.loadFailed"))
      } finally {
        setLoading(false)
        setRefreshing(false)
      }
    },
    [t]
  )

  useEffect(() => {
    void loadData(range)
  }, [loadData, range])

  const rangeOptions: Array<{ value: DashboardRange; label: string }> = [
    { value: "today", label: t("dashboardHome.rangeToday") },
    { value: "7d", label: t("dashboardHome.range7d") },
    { value: "30d", label: t("dashboardHome.range30d") },
  ]

  const retrieveFailPct = data ? toPercentage(data.aiStats.todayKnowledgeRetrieveFailRate) : 0
  const retrieveHitPct =
    data && data.aiStats.todayKnowledgeRetrieves > 0 ? Math.max(0, 100 - retrieveFailPct) : 0

  return (
    <div className="mx-auto flex w-full max-w-[1600px] flex-1 flex-col gap-5 p-4 lg:p-6">
      {/* -------------------------------------------------- 经营总览顶部头图 */}
      <div className="flex flex-col justify-between gap-4 rounded-2xl border border-border/80 bg-card px-5 py-4 shadow-2xs sm:flex-row sm:items-center">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-500/12 px-2.5 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300">
              <span className="size-1.5 rounded-full bg-emerald-500" />
              全渠道 AI 客服运行中
            </span>
            <span className="text-xs text-muted-foreground">
              栖光生活 LUMIHOME · 售前 / 售后 / VIP 协同中心
            </span>
          </div>
          <h1 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
            客服经营驾驶舱
          </h1>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex items-center rounded-xl border border-border bg-muted/60 p-1">
            {rangeOptions.map((item) => (
              <button
                key={item.value}
                type="button"
                onClick={() => setRange(item.value)}
                className={cn(
                  "rounded-lg px-3 py-1.5 text-xs font-medium transition",
                  range === item.value
                    ? "bg-card text-foreground shadow-xs"
                    : "text-muted-foreground hover:text-foreground"
                )}
              >
                {item.label}
              </button>
            ))}
          </div>

          <Button
            variant="outline"
            size="sm"
            className="h-9 rounded-xl border-border bg-card px-3 text-xs"
            onClick={() => void loadData(range, true)}
            disabled={loading || refreshing}
          >
            <RefreshCwIcon className={cn("mr-1.5 size-3.5", refreshing && "animate-spin")} />
            {t("dashboardHome.refresh")}
          </Button>
        </div>
      </div>

      {loading && !data ? (
        <LoadingState />
      ) : data ? (
        <>
          <SummaryCards summary={data.summary} />

          <TrendPanel
            title={t("dashboardHome.conversationTrend")}
            description={t("dashboardHome.conversationTrendDescription")}
            trend={data.conversationStats.trend}
            distribution={data.conversationStats.statusDistribution}
          />

          <div className="grid gap-4 xl:grid-cols-[1.1fr_0.9fr]">
            <TeamLoadPanel agentStats={data.agentStats} />

            {/* AI 能力与知识库效能面板 */}
            <Card className="rounded-2xl border-border/80 shadow-2xs">
              <CardHeader className="flex flex-row items-start justify-between gap-3 pb-3">
                <div>
                  <CardTitle className="flex items-center gap-2 text-base font-semibold">
                    <SparklesIcon className="size-4 text-primary" />
                    AI 智能体与知识库效能
                  </CardTitle>
                  <CardDescription className="mt-0.5 text-xs">
                    今日 RAG 知识检索命中质量、渠道在线状态与转人工统计
                  </CardDescription>
                </div>
                <Link
                  href="/dashboard/ai-agents"
                  className="inline-flex shrink-0 items-center gap-1 text-xs font-medium text-primary hover:underline"
                >
                  管理智能体
                  <ArrowUpRightIcon className="size-3.5" />
                </Link>
              </CardHeader>

              <CardContent className="grid gap-3 pt-1 sm:grid-cols-2">
                <AiStatTile
                  label={t("dashboardHome.enabledAiAgents")}
                  value={data.aiStats.enabledAiAgents}
                  hint="售前 / 售后 / VIP 已启用"
                />
                <AiStatTile
                  label={t("dashboardHome.enabledChannels")}
                  value={data.aiStats.enabledChannels}
                  hint="全渠道 100% 接管分流"
                />
                <AiStatTile
                  label={t("dashboardHome.todayKnowledgeRetrieves")}
                  value={data.aiStats.todayKnowledgeRetrieves}
                  hint={
                    data.aiStats.todayKnowledgeRetrieves > 0
                      ? `知识命中率 ${retrieveHitPct.toFixed(1)}%`
                      : "暂无检索记录"
                  }
                  accent="emerald"
                />
                <AiStatTile
                  label={t("dashboardHome.todayKnowledgeRetrieveFailRate")}
                  value={`${retrieveFailPct.toFixed(1)}%`}
                  hint={`未命中 ${data.aiStats.todayKnowledgeRetrieveFailCount} 次`}
                />
                <AiStatTile
                  label={t("dashboardHome.todayAgentRunFailCount")}
                  value={data.aiStats.todayAgentRunFailCount}
                  hint="系统运行稳定性监控"
                />
                <AiStatTile
                  label={t("dashboardHome.todayAiHandoffCount")}
                  value={data.aiStats.todayAiHandoffCount}
                  hint="复杂售后/VIP 无缝转人工"
                  accent="amber"
                />
              </CardContent>
            </Card>
          </div>

          <div className="grid gap-4 xl:grid-cols-[1.1fr_0.9fr]">
            <AlertList alerts={data.alerts} />

            {/* 快捷经营入口 */}
            <Card className="rounded-2xl border-border/80 shadow-2xs">
              <CardHeader className="pb-3">
                <CardTitle className="flex items-center gap-2 text-base font-semibold">
                  <CompassIcon className="size-4 text-primary" />
                  快捷经营入口
                </CardTitle>
                <CardDescription className="text-xs">
                  一键直达高频运营页面或打开访客端商城现场演示
                </CardDescription>
              </CardHeader>
              <CardContent className="grid gap-2.5 pt-0 sm:grid-cols-2">
                <QuickLinkTile
                  href="/workbench"
                  icon={<HeadphonesIcon className="size-4 text-primary" />}
                  title="人工接待工作台"
                  desc="实时接管转人工会话与处理工单"
                />
                <QuickLinkTile
                  href="/support/demo?channelId=web-presale"
                  external
                  icon={<StoreIcon className="size-4 text-primary" />}
                  title="栖光生活演示商城"
                  desc="打开访客端商城体验 AI 客服浮窗"
                />
                <QuickLinkTile
                  href="/dashboard/knowledge"
                  icon={<BookOpenIcon className="size-4 text-primary" />}
                  title="知识库与 FAQ"
                  desc="维护商品手册、故障排查与退换规则"
                />
                <QuickLinkTile
                  href="/dashboard/channels"
                  icon={<RadioIcon className="size-4 text-primary" />}
                  title="渠道与嵌入代码"
                  desc="管理官网售前、售后与 VIP 渠道配置"
                />
              </CardContent>
            </Card>
          </div>
        </>
      ) : (
        <Card className="rounded-2xl border-border/80 shadow-none">
          <CardContent className="flex min-h-60 flex-col items-center justify-center gap-2 p-6 text-sm text-muted-foreground">
            <BotIcon className="size-7 text-muted-foreground/60" />
            <span>{t("dashboardHome.empty")}</span>
          </CardContent>
        </Card>
      )}
    </div>
  )
}

function AiStatTile({
  label,
  value,
  hint,
  accent,
}: {
  label: string
  value: string | number
  hint: string
  accent?: "emerald" | "amber"
}) {
  return (
    <div className="rounded-xl border border-border/75 bg-muted/35 px-3.5 py-3 transition hover:border-primary/30">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-1 text-2xl font-semibold tracking-tight tabular-nums text-foreground">
        {value}
      </div>
      <div
        className={cn(
          "mt-1 text-[11px]",
          accent === "emerald"
            ? "font-medium text-emerald-700 dark:text-emerald-400"
            : accent === "amber"
              ? "font-medium text-amber-700 dark:text-amber-400"
              : "text-muted-foreground"
        )}
      >
        {hint}
      </div>
    </div>
  )
}

function QuickLinkTile({
  href,
  icon,
  title,
  desc,
  external,
}: {
  href: string
  icon: React.ReactNode
  title: string
  desc: string
  external?: boolean
}) {
  return (
    <Link
      href={href}
      target={external ? "_blank" : undefined}
      rel={external ? "noreferrer" : undefined}
      className="group flex items-start justify-between gap-2.5 rounded-xl border border-border/75 bg-muted/30 p-3.5 transition hover:border-primary/40 hover:bg-accent/50"
    >
      <div className="flex items-start gap-3">
        <div className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg bg-card shadow-2xs ring-1 ring-border/70">
          {icon}
        </div>
        <div>
          <div className="text-xs font-semibold text-foreground">{title}</div>
          <div className="mt-0.5 text-[11px] leading-4 text-muted-foreground">{desc}</div>
        </div>
      </div>
      <ArrowUpRightIcon className="size-3.5 shrink-0 text-muted-foreground/70 transition group-hover:translate-x-0.5 group-hover:-translate-y-0.5 group-hover:text-primary" />
    </Link>
  )
}
