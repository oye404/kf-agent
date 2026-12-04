"use client"

import { ArrowRightIcon, CheckCircle2Icon, ShieldAlertIcon } from "lucide-react"
import Link from "next/link"

import { Badge } from "@/components/ui/badge"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { useI18n } from "@/i18n/provider"
import type { DashboardAlert } from "@/lib/api/dashboard"

type AlertListProps = {
  alerts: DashboardAlert[]
}

function getAlertBadgeVariant(level: DashboardAlert["level"]) {
  if (level === "error") {
    return "destructive" as const
  }
  if (level === "warning") {
    return "secondary" as const
  }
  return "outline" as const
}

export function AlertList({ alerts }: AlertListProps) {
  const t = useI18n()

  return (
    <Card className="rounded-2xl border-border/80 shadow-2xs">
      <CardHeader className="pb-3">
        <CardTitle className="flex items-center gap-2 text-base font-semibold">
          <ShieldAlertIcon className="size-4 text-primary" />
          {t("dashboardHome.riskAlerts")}
        </CardTitle>
        <CardDescription className="text-xs">
          {t("dashboardHome.riskAlertsDescription")}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-2.5 pt-0">
        {alerts.length === 0 ? (
          <div className="flex items-center gap-3.5 rounded-xl border border-emerald-500/25 bg-emerald-500/8 px-4 py-4">
            <div className="flex size-9 shrink-0 items-center justify-center rounded-full bg-emerald-500/15 text-emerald-600 dark:text-emerald-400">
              <CheckCircle2Icon className="size-5" />
            </div>
            <div>
              <div className="text-sm font-semibold text-foreground">
                {t("dashboardHome.noRiskTitle")}
              </div>
              <div className="mt-0.5 text-xs text-muted-foreground">
                {t("dashboardHome.noRiskDescription")}
              </div>
            </div>
          </div>
        ) : (
          alerts.map((item) => (
            <Link key={item.id} href={item.link} className="group block">
              <div className="rounded-xl border border-border/80 bg-muted/35 p-3.5 transition hover:border-primary/40 hover:bg-accent/50">
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <div className="text-sm font-semibold text-foreground">{item.title}</div>
                      <Badge variant={getAlertBadgeVariant(item.level)} className="rounded-full">
                        {item.count}
                      </Badge>
                    </div>
                    <div className="mt-1 text-xs text-muted-foreground">
                      {item.description}
                    </div>
                  </div>
                  <ArrowRightIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground transition group-hover:translate-x-0.5 group-hover:text-primary" />
                </div>
              </div>
            </Link>
          ))
        )}
      </CardContent>
    </Card>
  )
}
