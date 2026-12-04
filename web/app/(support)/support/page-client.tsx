"use client"

import { Badge } from "@/components/ui/badge"
import { SupportPageLayout } from "@/app/(support)/support/_components/support-page-layout"
import { useI18n } from "@/i18n/provider"

export function SupportCenterHome() {
  const t = useI18n()

  return (
    <SupportPageLayout fullBleed>
      <section className="relative bg-[radial-gradient(circle_at_50%_-30%,#ddecff,transparent_55%)] px-5 py-12 sm:px-8 sm:py-18 dark:border-border dark:bg-[radial-gradient(circle_at_50%_-30%,rgba(36,117,252,.26),transparent_55%)]">
        <div className="relative mx-auto max-w-3xl text-center">
          <Badge variant="secondary" className="mb-5 bg-white/70 px-3 py-1 text-primary dark:bg-card/80">
            {t("supportPublic.home.badge")}
          </Badge>
          <h1 className="text-balance text-3xl font-semibold tracking-tight sm:text-5xl">
            {t("supportPublic.home.title")}
          </h1>
          <p className="mx-auto mt-4 max-w-xl text-pretty text-sm leading-6 text-muted-foreground sm:text-base">
            {t("supportPublic.home.description")}
          </p>
        </div>
      </section>

    </SupportPageLayout>
  )
}
