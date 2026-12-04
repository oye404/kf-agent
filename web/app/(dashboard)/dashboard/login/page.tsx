import {
  ArrowUpRightIcon,
  BotMessageSquareIcon,
  ShieldCheckIcon,
  SparklesIcon,
  StoreIcon,
  ZapIcon,
} from "lucide-react"
import Link from "next/link"
import { Suspense } from "react"

import { LoginForm } from "@/components/login-form"
import { ThemeToggle } from "@/components/theme-toggle"

export default function LoginPage() {
  return (
    <div className="grid min-h-svh bg-background lg:grid-cols-[1.08fr_0.92fr]">
      {/* 左侧：暖调炭黑品牌价值展示面板 */}
      <aside className="relative hidden flex-col justify-between overflow-hidden bg-[#121110] p-10 text-stone-100 lg:flex xl:p-14">
        <div
          aria-hidden
          className="pointer-events-none absolute -top-24 -left-24 size-96 rounded-full bg-amber-500/15 blur-3xl"
        />
        <div
          aria-hidden
          className="pointer-events-none absolute -right-24 -bottom-24 size-96 rounded-full bg-amber-600/12 blur-3xl"
        />

        <div className="relative z-10 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="flex size-10 items-center justify-center rounded-xl bg-amber-500 text-stone-950 shadow-lg shadow-amber-500/20">
              <SparklesIcon className="size-5" />
            </div>
            <div>
              <div className="text-sm font-semibold tracking-[0.16em] text-white">
                LUMIHOME · 栖光生活
              </div>
              <div className="text-xs text-stone-400">
                AI 智能客服与工单运营中枢
              </div>
            </div>
          </div>

          <span className="inline-flex items-center gap-1.5 rounded-full border border-white/10 bg-white/5 px-3 py-1 text-xs text-amber-300">
            <span className="size-1.5 rounded-full bg-emerald-400" />
            全渠道 AI 在岗中
          </span>
        </div>

        <div className="relative z-10 my-auto max-w-lg space-y-8 py-12">
          <div className="space-y-4">
            <p className="text-xs font-semibold tracking-[0.2em] text-amber-400 uppercase">
              ENTERPRISE AI CUSTOMER SERVICE
            </p>
            <h1 className="text-3xl font-semibold tracking-tight text-white xl:text-4xl xl:leading-[1.2]">
              让 AI 接住 80% 重复咨询，把人工留给高价值成交与 VIP。
            </h1>
            <p className="text-sm leading-7 text-stone-400">
              从售前选型对比、实时库存查询，到售后查单查物流、故障自查、自动建工单与情绪转人工，一套后台清晰掌控全店服务质量与人效。
            </p>
          </div>

          <div className="grid gap-3">
            <FeatureRow
              icon={<ZapIcon className="size-4 text-amber-400" />}
              title="7×24h 售前留单"
              desc="懂参数、会算满减价、实时查 SKU 库存，深夜咨询照样高效转化。"
            />
            <FeatureRow
              icon={<BotMessageSquareIcon className="size-4 text-amber-400" />}
              title="3 秒自动查单查物流"
              desc="直连 MCP 订单与快递轨迹服务，省下 70% 重复查询人工成本。"
            />
            <FeatureRow
              icon={<ShieldCheckIcon className="size-4 text-amber-400" />}
              title="严守规则 + 无缝转人工"
              desc="超期无理由礼貌守底线，物流异常自动建工单，VIP 与投诉优先人工接管。"
            />
          </div>
        </div>

        <div className="relative z-10 flex items-center justify-between border-t border-white/10 pt-6 text-xs text-stone-400">
          <span>栖光生活 · 中小企业 AI 客服落地示范</span>
          <Link
            href="/support/demo?channelId=web-presale"
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1.5 rounded-full border border-amber-500/30 bg-amber-500/10 px-3.5 py-1.5 font-medium text-amber-300 transition hover:bg-amber-500/20"
          >
            <StoreIcon className="size-3.5" />
            体验访客端演示商城
            <ArrowUpRightIcon className="size-3.5" />
          </Link>
        </div>
      </aside>

      {/* 右侧：登录表单区 */}
      <main className="relative flex flex-col justify-between p-6 sm:p-10">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5 lg:hidden">
            <div className="flex size-8 items-center justify-center rounded-lg bg-stone-950 text-amber-400 dark:bg-amber-500 dark:text-stone-950">
              <SparklesIcon className="size-4" />
            </div>
            <span className="text-sm font-semibold tracking-wider">栖光生活 · AI 客服后台</span>
          </div>
          <div className="ml-auto flex items-center gap-2">
            <Link
              href="/support/demo?channelId=web-presale"
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 rounded-full border border-border bg-card px-3 py-1.5 text-xs font-medium text-muted-foreground transition hover:text-foreground lg:hidden"
            >
              <StoreIcon className="size-3.5 text-primary" />
              演示商城
            </Link>
            <ThemeToggle />
          </div>
        </div>

        <div className="mx-auto flex w-full max-w-md flex-1 items-center justify-center py-8">
          <div className="w-full">
            <Suspense fallback={<div className="min-h-96" />}>
              <LoginForm />
            </Suspense>
          </div>
        </div>

        <div className="text-center text-xs text-muted-foreground">
          © 2026 LUMIHOME 栖光生活 · Powered by kf-agent
        </div>
      </main>
    </div>
  )
}

function FeatureRow({
  icon,
  title,
  desc,
}: {
  icon: React.ReactNode
  title: string
  desc: string
}) {
  return (
    <div className="flex items-start gap-3.5 rounded-2xl border border-white/8 bg-white/[0.03] px-4 py-3.5 backdrop-blur-xs">
      <div className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg bg-amber-500/15">
        {icon}
      </div>
      <div>
        <div className="text-sm font-semibold text-white">{title}</div>
        <div className="mt-0.5 text-xs leading-5 text-stone-400">{desc}</div>
      </div>
    </div>
  )
}
