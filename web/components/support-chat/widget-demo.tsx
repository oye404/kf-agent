"use client"

import { SignJWT } from "jose"
import {
  ArrowRightIcon,
  ArrowUpRightIcon,
  Building2Icon,
  CheckIcon,
  Code2Icon,
  CopyIcon,
  ExternalLinkIcon,
  HeadphonesIcon,
  MessageCircleIcon,
  PackageIcon,
  RefreshCwIcon,
  RotateCcwIcon,
  ShieldCheckIcon,
  SlidersHorizontalIcon,
  SparklesIcon,
  TruckIcon,
} from "lucide-react"
import { useEffect, useMemo, useRef, useState } from "react"
import { toast } from "sonner"

import {
  DEMO_CHANNEL_PRESETS,
  DEMO_ORDERS,
  DEMO_PRODUCTS,
  type DemoOrder,
  type DemoProduct,
} from "@/components/support-chat/lumihome-catalog"
import { ThemeToggle } from "@/components/theme-toggle"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { useI18n } from "@/i18n/provider"
import type { AgentDeskConfig } from "@/lib/sdk/config-types"
import { cn } from "@/lib/utils"

const STORAGE_KEY = "agent-desk-web-widget-test-config"
const DEFAULT_JWT_TTL_MINUTES = "30"
const INITIAL_CONFIG: AgentDeskConfig = {
  channelId: "web-presale",
  baseUrl: "",
  apiBaseUrl: "",
}

type AuthMode = "guest" | "jwt"
type CategoryFilter = "all" | DemoProduct["category"]

type WidgetDemoConfig = AgentDeskConfig & {
  authMode?: AuthMode
  jwtSecret?: string
  jwtUserId?: string
  jwtName?: string
  jwtTtlMinutes?: string
  customPosition?: "left" | "right"
  customThemeColor?: string
  customWidth?: string
}

const THEME_SWATCHES = [
  { label: "曜石黑", value: "" },
  { label: "琥珀棕", value: "#b45309" },
  { label: "科技紫", value: "#6c5ce7" },
  { label: "深海蓝", value: "#0f6cbd" },
  { label: "松柏绿", value: "#047857" },
]

function getDefaultConfig(defaultName: string): WidgetDemoConfig {
  if (typeof window === "undefined") {
    return INITIAL_CONFIG
  }

  let savedConfig: Partial<WidgetDemoConfig> = {}
  try {
    const savedText = window.localStorage.getItem(STORAGE_KEY)
    if (savedText) {
      savedConfig = JSON.parse(savedText) as Partial<WidgetDemoConfig>
    }
  } catch {
    savedConfig = {}
  }

  const query = new URLSearchParams(window.location.search)

  return {
    channelId: query.get("channelId") ?? savedConfig.channelId ?? "web-presale",
    baseUrl: "",
    apiBaseUrl: "",
    authMode: (query.get("authMode") as AuthMode | null) ?? savedConfig.authMode ?? "guest",
    jwtSecret: savedConfig.jwtSecret ?? "",
    jwtUserId: query.get("userId") ?? savedConfig.jwtUserId ?? "demo-user-001",
    jwtName: query.get("name") ?? savedConfig.jwtName ?? defaultName,
    jwtTtlMinutes: savedConfig.jwtTtlMinutes ?? DEFAULT_JWT_TTL_MINUTES,
    customPosition: savedConfig.customPosition ?? "right",
    customThemeColor: savedConfig.customThemeColor ?? "",
    customWidth: savedConfig.customWidth ?? "",
  }
}

function removeMountedWidget() {
  if (typeof window === "undefined") {
    return
  }

  window.AgentDeskWidget?.destroy()
  document
    .querySelectorAll(
      '[data-agent-desk-widget="launcher"], [data-agent-desk-widget="frame"], [data-agent-desk-widget="script"]'
    )
    .forEach((node) => node.remove())

  delete window.AgentDeskConfig
  delete window.__CS_AI_AGENT_WIDGET_CONFIG__
  delete window.__CS_AI_AGENT_WIDGET_STATE__
  delete window.AgentDeskWidget
}

function injectWidget(config: AgentDeskConfig, onReady?: () => void) {
  removeMountedWidget()
  window.AgentDeskConfig = config

  const script = document.createElement("script")
  script.async = true
  script.src = `${window.location.origin}/sdk/agent-desk-sdk.min.js`
  script.dataset.agentDeskWidget = "script"
  if (onReady) {
    script.onload = () => {
      window.setTimeout(onReady, 180)
    }
  }
  document.body.appendChild(script)
}

function buildWidgetConfig(config: WidgetDemoConfig): AgentDeskConfig {
  const nextConfig: AgentDeskConfig = {
    channelId: config.channelId.trim(),
    baseUrl: "",
    apiBaseUrl: "",
  }
  if (config.customPosition && config.customPosition !== "right") {
    nextConfig.position = config.customPosition
  }
  if (config.customThemeColor?.trim()) {
    nextConfig.themeColor = config.customThemeColor.trim()
  }
  if (config.customWidth?.trim()) {
    nextConfig.width = config.customWidth.trim()
  }
  if (config.authMode === "jwt") {
    nextConfig.getUserToken = undefined
  }
  return nextConfig
}

async function signUserToken(config: WidgetDemoConfig, t: (key: string) => string) {
  const userId = (config.jwtUserId || "").trim()
  const name = (config.jwtName || "").trim()
  const secret = (config.jwtSecret || "").trim()
  const ttl = Number(config.jwtTtlMinutes || DEFAULT_JWT_TTL_MINUTES)

  if (!userId) {
    throw new Error(t("widgetDemo.missingUserId"))
  }
  if (!name) {
    throw new Error(t("widgetDemo.missingName"))
  }
  if (!secret) {
    throw new Error(t("widgetDemo.missingSecret"))
  }
  if (!Number.isFinite(ttl) || ttl <= 0) {
    throw new Error(t("widgetDemo.invalidTtl"))
  }

  return new SignJWT({ userId, name })
    .setProtectedHeader({ alg: "HS256", typ: "JWT" })
    .setIssuedAt()
    .setExpirationTime(`${ttl}m`)
    .sign(new TextEncoder().encode(secret))
}

function syncUrlChannel(channelId: string) {
  if (typeof window === "undefined") {
    return
  }
  const url = new URL(window.location.href)
  if (channelId) {
    url.searchParams.set("channelId", channelId)
  } else {
    url.searchParams.delete("channelId")
  }
  window.history.replaceState({}, "", url.toString())
}

function formatPrice(value: number) {
  return `¥${value.toLocaleString("zh-CN")}`
}

export function SupportWidgetDemo() {
  const t = useI18n()
  const [config, setConfig] = useState<WidgetDemoConfig>({
    ...INITIAL_CONFIG,
    authMode: "guest",
    jwtSecret: "",
    jwtUserId: "demo-user-001",
    jwtName: t("widgetDemo.defaultName"),
    jwtTtlMinutes: DEFAULT_JWT_TTL_MINUTES,
    customPosition: "right",
    customThemeColor: "",
    customWidth: "",
  })
  const [status, setStatus] = useState(t("widgetDemo.missingChannel"))
  const [isMounted, setIsMounted] = useState(false)
  const [origin, setOrigin] = useState("")
  const [generatedToken, setGeneratedToken] = useState("")
  const [latestDirectChatUrl, setLatestDirectChatUrl] = useState("")
  const [copied, setCopied] = useState(false)
  const [snippetCopied, setSnippetCopied] = useState(false)
  const [devSheetOpen, setDevSheetOpen] = useState(false)
  const [activeCategory, setActiveCategory] = useState<CategoryFilter>("all")
  const [copiedKey, setCopiedKey] = useState<string | null>(null)
  const mountedConfigRef = useRef<WidgetDemoConfig>(config)

  const activePreset = useMemo(() => {
    return (
      DEMO_CHANNEL_PRESETS.find((preset) => preset.id === config.channelId.trim()) ??
      DEMO_CHANNEL_PRESETS[0]
    )
  }, [config.channelId])

  const filteredProducts = useMemo(() => {
    if (activeCategory === "all") {
      return DEMO_PRODUCTS
    }
    return DEMO_PRODUCTS.filter((item) => item.category === activeCategory)
  }, [activeCategory])

  async function mountWidget(configToMount: WidgetDemoConfig, options?: { openAfterMount?: boolean }) {
    const cleanConfig: WidgetDemoConfig = {
      ...configToMount,
      channelId: configToMount.channelId.trim(),
      baseUrl: "",
      apiBaseUrl: "",
      getUserToken: undefined,
    }
    const nextConfig = buildWidgetConfig(cleanConfig)
    if (cleanConfig.authMode === "jwt") {
      nextConfig.getUserToken = () => signUserToken(cleanConfig, t)
    }

    mountedConfigRef.current = cleanConfig
    setConfig(cleanConfig)
    setGeneratedToken("")
    setLatestDirectChatUrl("")
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(cleanConfig))
    syncUrlChannel(cleanConfig.channelId)

    if (!nextConfig.channelId) {
      removeMountedWidget()
      setIsMounted(false)
      setStatus(t("widgetDemo.missingChannel"))
      return
    }

    injectWidget(nextConfig, () => {
      if (options?.openAfterMount) {
        void window.AgentDeskWidget?.open()
      }
    })
    setIsMounted(true)
    setStatus(
      cleanConfig.authMode === "jwt"
        ? t("widgetDemo.mountedJwt")
        : t("widgetDemo.mountedGuest")
    )
  }

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const initialConfig = getDefaultConfig(t("widgetDemo.defaultName"))
      setOrigin(window.location.origin)
      setConfig(initialConfig)
      setStatus(initialConfig.channelId ? t("widgetDemo.mounted") : t("widgetDemo.missingChannel"))

      if (initialConfig.channelId) {
        void mountWidget(initialConfig).catch((error) => {
          removeMountedWidget()
          setIsMounted(false)
          setGeneratedToken("")
          setStatus(error instanceof Error ? error.message : t("widgetDemo.mountFailed"))
        })
      }
    }, 0)

    return () => {
      window.clearTimeout(timer)
      removeMountedWidget()
    }
  }, [t])

  const snippet = useMemo(() => {
    const scriptSrc = origin
      ? `${origin}/sdk/agent-desk-sdk.min.js`
      : "/sdk/agent-desk-sdk.min.js"

    const configLines = [`    channelId: "${config.channelId || ""}"`]
    if (config.customPosition && config.customPosition !== "right") {
      configLines.push(`    position: "${config.customPosition}"`)
    }
    if (config.customThemeColor?.trim()) {
      configLines.push(`    themeColor: "${config.customThemeColor.trim()}"`)
    }
    if (config.customWidth?.trim()) {
      configLines.push(`    width: "${config.customWidth.trim()}"`)
    }
    if (config.authMode === "jwt") {
      configLines.push(`    async getUserToken() {
      const res = await fetch("/api/support/user-token", { credentials: "include" });
      const data = await res.json();
      return data.userToken;
    }`)
    }

    return `<script>
  window.AgentDeskConfig = {
${configLines.join(",\n")}
  };
</script>
<script async src="${scriptSrc}"></script>`
  }, [
    config.authMode,
    config.channelId,
    config.customPosition,
    config.customThemeColor,
    config.customWidth,
    origin,
  ])

  function updateField<K extends keyof WidgetDemoConfig>(
    key: K,
    value: WidgetDemoConfig[K]
  ) {
    setConfig((current) => ({ ...current, [key]: value }))
  }

  async function handleSwitchChannel(channelId: string, options?: { openAfterMount?: boolean }) {
    const nextConfig: WidgetDemoConfig = {
      ...config,
      channelId,
      customThemeColor: "",
    }
    try {
      await mountWidget(nextConfig, options)
      const preset = DEMO_CHANNEL_PRESETS.find((item) => item.id === channelId)
      if (!options?.openAfterMount) {
        toast.success(`已切换至「${preset?.label ?? channelId}」渠道`)
      }
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t("widgetDemo.mountFailed"))
    }
  }

  async function handleOpenWidget() {
    if (!isMounted && config.channelId) {
      await mountWidget(config, { openAfterMount: true })
      return
    }
    if (window.AgentDeskWidget) {
      await window.AgentDeskWidget.open()
    } else {
      toast.info("客服浮窗正在初始化，请稍候片刻")
    }
  }

  async function handleResetVisitorSession() {
    if (typeof window === "undefined") {
      return
    }
    const keysToRemove: string[] = []
    for (let i = 0; i < window.localStorage.length; i += 1) {
      const k = window.localStorage.key(i)
      if (k && k !== STORAGE_KEY && (k.includes("agent") || k.includes("visitor") || k.includes("support") || k.includes("chat"))) {
        keysToRemove.push(k)
      }
    }
    keysToRemove.forEach((k) => window.localStorage.removeItem(k))
    await mountWidget(config, { openAfterMount: true })
    toast.success("已重置访客缓存并开启全新会话")
  }

  async function handleCopyText(text: string, key: string, message: string) {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedKey(key)
      window.setTimeout(() => {
        setCopiedKey((curr) => (curr === key ? null : curr))
      }, 1800)
      toast.success(message)
    } catch {
      toast.error("复制失败，请手动复制")
    }
  }

  async function handleAskPrompt(prompt: string, targetChannelId?: string) {
    try {
      await navigator.clipboard.writeText(prompt)
    } catch {
      // Clipboard may be blocked in non-HTTPS contexts; still open widget
    }

    const shouldSwitch = Boolean(targetChannelId && targetChannelId !== config.channelId.trim())
    if (shouldSwitch && targetChannelId) {
      const targetPreset = DEMO_CHANNEL_PRESETS.find((p) => p.id === targetChannelId)
      toast.success(
        `已切换至「${targetPreset?.label ?? targetChannelId}」并复制提问，请直接粘贴发送`,
        { duration: 3600 }
      )
      await handleSwitchChannel(targetChannelId, { openAfterMount: true })
      return
    }

    toast.success("已复制演示提问，请在右下角客服窗口直接粘贴发送", { duration: 3200 })
    await handleOpenWidget()
  }

  async function handleMount() {
    try {
      await mountWidget(config)
      toast.success("客服浮窗已重新挂载")
    } catch (error) {
      removeMountedWidget()
      setIsMounted(false)
      setGeneratedToken("")
      setStatus(error instanceof Error ? error.message : t("widgetDemo.mountFailed"))
    }
  }

  async function handleCopyDirectUrl() {
    if (!window.AgentDeskWidget || typeof navigator === "undefined") {
      return
    }
    try {
      const url = await window.AgentDeskWidget.getChatUrl()
      setLatestDirectChatUrl(url)
      if (config.authMode === "jwt") {
        setGeneratedToken(new URL(url).searchParams.get("userToken") || "")
      }
      await navigator.clipboard.writeText(url)
      setCopied(true)
      toast.success("已复制直连对话 URL")
      window.setTimeout(() => setCopied(false), 1600)
    } catch (error) {
      setStatus(error instanceof Error ? error.message : t("widgetDemo.linkFailed"))
    }
  }

  async function handleOpenDirectChat() {
    if (!window.AgentDeskWidget) {
      return
    }
    try {
      const url = await window.AgentDeskWidget.getChatUrl()
      setLatestDirectChatUrl(url)
      if (config.authMode === "jwt") {
        setGeneratedToken(new URL(url).searchParams.get("userToken") || "")
      }
      window.open(url, "_blank", "noopener,noreferrer")
    } catch (error) {
      setStatus(error instanceof Error ? error.message : t("widgetDemo.linkFailed"))
    }
  }

  async function handleCopySnippet() {
    if (typeof navigator === "undefined") {
      return
    }
    await navigator.clipboard.writeText(snippet)
    setSnippetCopied(true)
    toast.success(t("widgetDemo.copiedSnippet"))
    window.setTimeout(() => setSnippetCopied(false), 1600)
  }

  return (
    <div className="min-h-svh bg-[#FAF9F6] text-stone-900 antialiased dark:bg-[#0D0E12] dark:text-stone-100">
      {/* -------------------------------------------------- 顶部极简演示控制条 */}
      <div className="sticky top-0 z-40 border-b border-stone-800 bg-stone-950/95 pt-[env(safe-area-inset-top)] text-stone-100 backdrop-blur-md">
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-2 px-3 py-2 sm:flex-wrap sm:px-6">
          <div className="flex min-w-0 items-center gap-2 sm:flex-wrap sm:gap-3">
            <span className="hidden items-center gap-1.5 rounded-full bg-white/10 px-2.5 py-0.5 text-[11px] font-medium tracking-wide text-amber-300 sm:inline-flex">
              <span
                className={cn(
                  "size-1.5 rounded-full",
                  isMounted ? "bg-emerald-400" : "bg-stone-500"
                )}
              />
              AI 客服演示沙盒
            </span>

            <div className="flex items-center rounded-full bg-white/10 p-0.5">
              {DEMO_CHANNEL_PRESETS.map((preset) => {
                const active = config.channelId.trim() === preset.id
                return (
                  <button
                    key={preset.id}
                    type="button"
                    onClick={() => void handleSwitchChannel(preset.id)}
                    className={cn(
                      "rounded-full px-2.5 py-1 text-[11px] font-medium whitespace-nowrap transition sm:px-3 sm:text-xs",
                      active
                        ? "bg-white text-stone-950 shadow-xs"
                        : "text-stone-300 hover:text-white"
                    )}
                  >
                    <span className="hidden sm:inline">{preset.label}</span>
                    <span className="sm:hidden">{preset.shortLabel}</span>
                  </button>
                )
              })}
            </div>

            {!DEMO_CHANNEL_PRESETS.some((p) => p.id === config.channelId.trim()) && config.channelId ? (
              <span className="hidden rounded-full border border-white/15 px-2.5 py-0.5 font-mono text-[11px] text-stone-300 sm:inline-flex">
                {config.channelId}
              </span>
            ) : null}
          </div>

          <div className="flex shrink-0 items-center gap-1.5 sm:gap-2">
            <button
              type="button"
              onClick={() => void handleOpenWidget()}
              className="inline-flex items-center gap-1 rounded-full bg-amber-500 px-2.5 py-1 text-[11px] font-semibold whitespace-nowrap text-stone-950 transition hover:bg-amber-400 sm:gap-1.5 sm:px-3 sm:text-xs"
            >
              <MessageCircleIcon className="size-3.5" />
              <span className="hidden sm:inline">唤起客服</span>
              <span className="sm:hidden">客服</span>
            </button>
            <button
              type="button"
              onClick={() => void handleResetVisitorSession()}
              title="清除本地访客记录并重新开启新对话"
              aria-label="开启新会话"
              className="inline-flex items-center gap-1 rounded-full border border-white/15 bg-white/5 px-2 py-1 text-xs text-stone-200 transition hover:bg-white/15 sm:px-2.5"
            >
              <RotateCcwIcon className="size-3.5" />
              <span className="hidden md:inline">新会话</span>
            </button>
            <button
              type="button"
              onClick={() => setDevSheetOpen(true)}
              aria-label="开发者配置"
              className="inline-flex items-center gap-1 rounded-full border border-white/15 bg-white/5 px-2 py-1 text-[11px] whitespace-nowrap text-stone-200 transition hover:bg-white/15 sm:gap-1.5 sm:px-2.5 sm:text-xs"
            >
              <SlidersHorizontalIcon className="size-3.5" />
              <span className="hidden sm:inline">开发者配置</span>
              <span className="sm:hidden">配置</span>
            </button>
          </div>
        </div>
      </div>

      {/* -------------------------------------------------- 栖光生活官网导航 */}
      <header className="border-b border-stone-200/80 bg-[#FAF9F6]/90 backdrop-blur-md dark:border-stone-800/80 dark:bg-[#0D0E12]/90">
        <div className="mx-auto flex h-14 max-w-7xl items-center justify-between gap-2 px-4 sm:h-16 sm:px-6">
          <div className="flex min-w-0 items-center gap-8">
            <a href="#top" className="flex items-baseline gap-1.5 sm:gap-2">
              <span className="text-base font-semibold tracking-[0.16em] text-stone-950 sm:text-lg sm:tracking-[0.18em] dark:text-white">
                LUMIHOME
              </span>
              <span className="text-[11px] font-medium tracking-widest text-stone-500 sm:text-xs dark:text-stone-400">
                栖光生活
              </span>
            </a>

            <nav className="hidden items-center gap-6 text-sm text-stone-600 md:flex dark:text-stone-300">
              <a href="#products" className="transition hover:text-stone-950 dark:hover:text-white">
                全部商品
              </a>
              <a href="#orders" className="transition hover:text-stone-950 dark:hover:text-white">
                我的订单
              </a>
              <a href="#service" className="transition hover:text-stone-950 dark:hover:text-white">
                质保与企业采购
              </a>
            </nav>
          </div>

          <div className="flex shrink-0 items-center gap-1.5 sm:gap-3">
            <span className="hidden rounded-full bg-amber-100/80 px-3 py-1 text-xs font-medium text-amber-900 lg:inline-flex dark:bg-amber-500/15 dark:text-amber-300">
              满 1000 减 100 · 满 2000 减 260 · 顺丰包邮
            </span>
            <ThemeToggle />
            <button
              type="button"
              onClick={() => void handleOpenWidget()}
              className="inline-flex items-center gap-1.5 rounded-full bg-stone-950 px-3 py-1.5 text-xs font-medium whitespace-nowrap text-white transition hover:bg-stone-800 sm:px-4 sm:py-2 dark:bg-white dark:text-stone-950 dark:hover:bg-stone-200"
            >
              <HeadphonesIcon className="size-3.5" />
              在线咨询
            </button>
          </div>
        </div>

        {/* 移动端快捷锚点导航条 */}
        <div className="border-t border-stone-200/70 md:hidden dark:border-stone-800/70">
          <div className="flex items-center gap-4 overflow-x-auto px-4 py-2 text-xs text-stone-600 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden dark:text-stone-300">
            <a href="#products" className="shrink-0 font-medium transition hover:text-stone-950 dark:hover:text-white">
              全部商品
            </a>
            <a href="#orders" className="shrink-0 font-medium transition hover:text-stone-950 dark:hover:text-white">
              我的订单
            </a>
            <a href="#service" className="shrink-0 font-medium transition hover:text-stone-950 dark:hover:text-white">
              质保与企业采购
            </a>
            <span className="ml-auto shrink-0 rounded-full bg-amber-100/80 px-2.5 py-0.5 text-[11px] font-medium text-amber-900 dark:bg-amber-500/15 dark:text-amber-300">
              满1000减100 · 顺丰包邮
            </span>
          </div>
        </div>
      </header>

      <main id="top">
        {/* -------------------------------------------------- Editorial Hero */}
        <section className="relative overflow-hidden border-b border-stone-200/70 dark:border-stone-800/70">
          <div className="mx-auto grid max-w-7xl items-center gap-7 px-4 py-8 sm:gap-10 sm:px-6 sm:py-12 lg:grid-cols-[1.1fr_0.9fr] lg:py-16">
            <div className="min-w-0 space-y-4 sm:space-y-6">
              <div className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-stone-200 bg-white px-3 py-1 text-[11px] font-medium text-stone-600 shadow-2xs sm:gap-2 sm:text-xs dark:border-stone-800 dark:bg-stone-900 dark:text-stone-300">
                <SparklesIcon className="size-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
                <span className="truncate">{activePreset.heroKicker}</span>
              </div>

              <h1 className="text-[26px] leading-[1.24] font-semibold tracking-tight text-stone-950 sm:text-4xl lg:text-[42px] lg:leading-[1.18] dark:text-white">
                {activePreset.heroTitle}
              </h1>

              <p className="max-w-xl text-sm leading-6 text-stone-600 sm:text-base sm:leading-7 dark:text-stone-300">
                {activePreset.heroSubtitle}
              </p>

              <div className="grid grid-cols-2 gap-2.5 pt-1 sm:flex sm:flex-wrap sm:items-center sm:gap-3">
                <button
                  type="button"
                  onClick={() => void handleOpenWidget()}
                  className="inline-flex items-center justify-center gap-1.5 rounded-full bg-stone-950 px-4 py-2.5 text-xs font-medium text-white shadow-sm transition hover:bg-stone-800 sm:gap-2 sm:px-6 sm:py-3 sm:text-sm dark:bg-white dark:text-stone-950 dark:hover:bg-stone-200"
                >
                  <MessageCircleIcon className="size-4 shrink-0" />
                  <span className="truncate">{activePreset.heroPrimaryCta}</span>
                </button>
                <a
                  href="#orders"
                  className="inline-flex items-center justify-center gap-1.5 rounded-full border border-stone-300 bg-white px-4 py-2.5 text-xs font-medium text-stone-800 transition hover:border-stone-400 hover:bg-stone-50 sm:px-5 sm:py-3 sm:text-sm dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
                >
                  <span>查看演示订单</span>
                  <ArrowRightIcon className="size-3.5 shrink-0 sm:size-4" />
                </a>
              </div>

              {/* 一键复制提问体验条 */}
              <div className="pt-1 sm:pt-2">
                <div className="mb-2 flex items-center gap-2 text-xs font-medium text-stone-500 sm:mb-2.5 dark:text-stone-400">
                  <span>点击下方真实客户问题，自动复制并呼出客服体验：</span>
                </div>
                <div className="-mx-4 flex gap-2 overflow-x-auto px-4 pb-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden sm:mx-0 sm:flex-wrap sm:overflow-visible sm:px-0 sm:pb-0">
                  {activePreset.suggestedPrompts.map((item) => (
                    <button
                      key={item.label}
                      type="button"
                      onClick={() => void handleAskPrompt(item.prompt)}
                      className="group inline-flex shrink-0 items-center gap-1.5 rounded-full border border-stone-200/90 bg-white px-3 py-1.5 text-xs font-medium whitespace-nowrap text-stone-700 transition hover:border-amber-500/60 hover:bg-amber-50/60 hover:text-stone-950 sm:px-3.5 dark:border-stone-800 dark:bg-stone-900/90 dark:text-stone-300 dark:hover:border-amber-500/50 dark:hover:text-white"
                    >
                      <span>{item.label}</span>
                      <ArrowUpRightIcon className="size-3 text-stone-400 transition group-hover:text-amber-600 dark:group-hover:text-amber-400" />
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {/* Hero 棚拍主视觉 */}
            <div className="relative min-w-0">
              <div className="overflow-hidden rounded-2xl border border-stone-200/80 bg-[#EFECE6] shadow-xl shadow-stone-900/5 sm:rounded-3xl dark:border-stone-800 dark:bg-stone-900">
                <img
                  src="/demo/lumihome/hero-coffee.jpg"
                  alt="栖光生活 Barista Pro 意式咖啡机清晨场景"
                  className="aspect-[4/3] w-full object-cover"
                />
              </div>

              <div className="mt-3 flex items-center justify-between gap-3 rounded-2xl border border-stone-200/90 bg-white/95 px-3.5 py-3 shadow-md backdrop-blur-md sm:absolute sm:right-4 sm:bottom-4 sm:left-4 sm:mt-0 sm:px-4 dark:border-stone-700/80 dark:bg-stone-950/90">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="text-sm font-semibold text-stone-950 dark:text-white">
                      Barista Pro 研磨一体咖啡机
                    </span>
                    <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-medium whitespace-nowrap text-amber-800 dark:bg-amber-500/20 dark:text-amber-300">
                      满减到手 ¥2,039
                    </span>
                  </div>
                  <p className="mt-0.5 text-xs text-stone-500 dark:text-stone-400">
                    30 档金属锥刀 · 双加热块一键出杯 · 曜石黑仅剩 7 台
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() =>
                    void handleAskPrompt(
                      "请问 Barista Pro 曜石黑（LH-CF-202）和燕麦白（LH-CF-203）哪个有现货？满减后多少钱？",
                      "web-presale"
                    )
                  }
                  className="shrink-0 rounded-full bg-stone-900 px-3.5 py-1.5 text-xs font-medium whitespace-nowrap text-white transition hover:bg-stone-700 dark:bg-white dark:text-stone-950"
                >
                  问客服
                </button>
              </div>
            </div>
          </div>
        </section>

        {/* -------------------------------------------------- 商品橱窗 */}
        <section id="products" className="mx-auto max-w-7xl px-4 py-10 sm:px-6 sm:py-14">
          <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
            <div>
              <p className="text-xs font-semibold tracking-[0.16em] text-amber-700 uppercase dark:text-amber-400">
                ALL PRODUCTS · REAL SKU INVENTORY
              </p>
              <h2 className="mt-1.5 text-xl font-semibold tracking-tight text-stone-950 sm:text-2xl dark:text-white">
                全系精选商品
              </h2>
              <p className="mt-1 text-xs leading-5 text-stone-500 sm:text-sm dark:text-stone-400">
                页面每款 SKU、价格与库存状态（现货 / 低库存预警 / 断货补仓）均与后台知识库及 MCP 实时同步。
              </p>
            </div>

            <div className="-mx-4 flex gap-1.5 overflow-x-auto px-4 pb-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden sm:mx-0 sm:flex-wrap sm:overflow-visible sm:px-0 sm:pb-0">
              {(
                [
                  { id: "all", label: `全部 (${DEMO_PRODUCTS.length})` },
                  { id: "coffee", label: "咖啡饮品" },
                  { id: "kitchen", label: "厨房轻烹" },
                  { id: "living", label: "居家舒享" },
                  { id: "accessory", label: "原装耗材" },
                ] as Array<{ id: CategoryFilter; label: string }>
              ).map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setActiveCategory(tab.id)}
                  className={cn(
                    "shrink-0 rounded-full px-3.5 py-1.5 text-xs font-medium whitespace-nowrap transition",
                    activeCategory === tab.id
                      ? "bg-stone-950 text-white dark:bg-white dark:text-stone-950"
                      : "border border-stone-200 bg-white text-stone-600 hover:border-stone-300 hover:text-stone-950 dark:border-stone-800 dark:bg-stone-900 dark:text-stone-300"
                  )}
                >
                  {tab.label}
                </button>
              ))}
            </div>
          </div>

          <div className="mt-6 grid grid-cols-1 gap-4 sm:mt-8 sm:grid-cols-2 sm:gap-6 lg:grid-cols-3">
            {filteredProducts.map((product) => (
              <ProductCard
                key={product.sku}
                product={product}
                copied={copiedKey === product.sku}
                onCopySku={() =>
                  void handleCopyText(product.sku, product.sku, `已复制 SKU：${product.sku}`)
                }
                onAsk={() => void handleAskPrompt(product.askPrompt, "web-presale")}
              />
            ))}
          </div>
        </section>

        {/* -------------------------------------------------- 我的演示订单专区 */}
        <section
          id="orders"
          className="border-y border-stone-200/80 bg-white/80 py-10 sm:py-14 dark:border-stone-800/80 dark:bg-stone-950/40"
        >
          <div className="mx-auto max-w-7xl px-4 sm:px-6">
            <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
              <div>
                <p className="text-xs font-semibold tracking-[0.16em] text-amber-700 uppercase dark:text-amber-400">
                  LIVE ORDER & LOGISTICS MCP SANDBOX
                </p>
                <h2 className="mt-1.5 text-xl font-semibold tracking-tight text-stone-950 sm:text-2xl dark:text-white">
                  模拟会员订单中心（售后与履约演示）
                </h2>
                <p className="mt-1 max-w-2xl text-xs leading-5 text-stone-500 sm:text-sm dark:text-stone-400">
                  以下 6 笔订单真实存在于后台数据库与 MCP 物流服务中。演示时无需背单号，直接点击「用此单测试客服」，即可体验 3 秒查单、物流异常建工单、7 天退换与超期守底线。
                </p>
              </div>
              <button
                type="button"
                onClick={() => void handleSwitchChannel("web-aftersale", { openAfterMount: true })}
                className="inline-flex w-full shrink-0 items-center justify-center gap-1.5 rounded-full border border-amber-300 bg-amber-50 px-4 py-2.5 text-xs font-semibold text-amber-900 transition hover:bg-amber-100 sm:w-auto sm:py-2 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300"
              >
                <HeadphonesIcon className="size-3.5" />
                切换售后专家并打开浮窗
              </button>
            </div>

            <div className="mt-6 grid grid-cols-1 gap-3.5 sm:mt-8 sm:gap-4 lg:grid-cols-2">
              {DEMO_ORDERS.map((order) => (
                <OrderDemoCard
                  key={order.orderNo}
                  order={order}
                  copied={copiedKey === order.orderNo}
                  onCopyOrderNo={() =>
                    void handleCopyText(order.orderNo, order.orderNo, `已复制订单号：${order.orderNo}`)
                  }
                  onTestOrder={() =>
                    void handleAskPrompt(order.testPrompt, order.recommendedChannel)
                  }
                />
              ))}
            </div>
          </div>
        </section>

        {/* -------------------------------------------------- 品牌服务保障带 */}
        <section id="service" className="mx-auto max-w-7xl px-4 py-10 sm:px-6 sm:py-14">
          <div className="grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
            <ServicePillar
              icon={<TruckIcon className="size-4 text-amber-700 sm:size-5 dark:text-amber-400" />}
              title="16:00 前顺丰当日发"
              desc="上海 / 杭州双仓就近发运，全店主机默认顺丰包邮，江浙沪次日达。"
            />
            <ServicePillar
              icon={<RefreshCwIcon className="size-4 text-amber-700 sm:size-5 dark:text-amber-400" />}
              title="7 天无理由 + 15 天保价"
              desc="全店赠送最高 18 元退货运费险；签收 15 天内官方降价一键退差价。"
            />
            <ServicePillar
              icon={<ShieldCheckIcon className="size-4 text-amber-700 sm:size-5 dark:text-amber-400" />}
              title="30 天换新 · 1 年整机质保"
              desc="30 天性能故障只换不修，核心电机/水泵 3 年质保，80% 异常支持 AI 1 分钟自查。"
            />
            <ServicePillar
              icon={<Building2Icon className="size-4 text-amber-700 sm:size-5 dark:text-amber-400" />}
              title="企业团购 · 13% 数电专票"
              desc="满 10 台享 85~92 折企业价，支持对公打款、正式合同与免费机身激光刻字。"
            />
          </div>
        </section>
      </main>

      {/* -------------------------------------------------- 简洁页脚 */}
      <footer className="border-t border-stone-200/80 bg-white/60 pt-8 pb-[max(6rem,calc(5rem+env(safe-area-inset-bottom)))] sm:py-8 dark:border-stone-800/80 dark:bg-stone-950/60">
        <div className="mx-auto flex max-w-7xl flex-col items-start justify-between gap-4 px-4 text-xs text-stone-500 sm:flex-row sm:items-center sm:px-6 dark:text-stone-400">
          <div className="space-y-1">
            <div className="font-semibold tracking-[0.16em] text-stone-800 dark:text-stone-200">
              LUMIHOME 栖光生活 · AI 智能客服演示站
            </div>
            <div>
              本页面用于演示 kf-agent 客服浮窗嵌入真实电商官网的效果，右下角对话直连本地 AI Agent、RAG 知识库与 MCP 订单系统。
            </div>
          </div>
          <button
            type="button"
            onClick={() => setDevSheetOpen(true)}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-stone-300 bg-white px-3.5 py-2 font-medium text-stone-700 transition hover:border-stone-400 hover:text-stone-950 sm:py-1.5 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
          >
            <Code2Icon className="size-3.5" />
            查看 SDK 接入代码与配置
          </button>
        </div>
      </footer>

      {/* -------------------------------------------------- 开发者配置与接入抽屉 */}
      <Sheet open={devSheetOpen} onOpenChange={setDevSheetOpen}>
        <SheetContent
          side="right"
          className="w-full overflow-y-auto border-l border-border bg-background p-0 sm:max-w-lg"
        >
          <SheetHeader className="border-b border-border px-4 pt-[max(1.25rem,env(safe-area-inset-top))] pb-4 sm:px-6 sm:py-5">
            <SheetTitle className="flex items-center gap-2 text-base">
              <SlidersHorizontalIcon className="size-4 text-primary" />
              {t("widgetDemo.title")}
            </SheetTitle>
            <SheetDescription className="flex items-center gap-2 text-xs">
              <span
                className={cn(
                  "inline-block size-2 rounded-full",
                  isMounted ? "bg-emerald-500" : "bg-muted-foreground/50"
                )}
              />
              {status}
            </SheetDescription>
          </SheetHeader>

          <div className="space-y-6 p-4 pb-[calc(1.5rem+env(safe-area-inset-bottom))] sm:p-6">
            {/* 渠道与身份配置 */}
            <div className="space-y-4">
              <div className="text-xs font-semibold tracking-wider text-muted-foreground uppercase">
                渠道与鉴权配置
              </div>

              <div className="flex flex-wrap gap-1.5">
                {DEMO_CHANNEL_PRESETS.map((preset) => (
                  <button
                    key={preset.id}
                    type="button"
                    onClick={() => updateField("channelId", preset.id)}
                    className={cn(
                      "rounded-md border px-2.5 py-1 text-xs font-medium transition",
                      config.channelId.trim() === preset.id
                        ? "border-primary bg-primary/10 text-primary"
                        : "border-border bg-card text-muted-foreground hover:text-foreground"
                    )}
                  >
                    {preset.label} ({preset.id})
                  </button>
                ))}
              </div>

              <TextField
                label="channelId"
                value={config.channelId}
                onChange={(value) => updateField("channelId", value)}
              />

              <SegmentedControl
                label={t("widgetDemo.authMode")}
                value={config.authMode || "guest"}
                onChange={(value) => updateField("authMode", value)}
                options={[
                  { label: t("widgetDemo.guest"), value: "guest" },
                  { label: t("widgetDemo.jwtUser"), value: "jwt" },
                ]}
              />

              {config.authMode === "jwt" ? (
                <div className="grid gap-3 rounded-lg border border-border bg-muted/30 p-3.5">
                  <div className="rounded-md bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300">
                    {t("widgetDemo.jwtNotice")}
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <TextField
                      label="userId"
                      value={config.jwtUserId}
                      onChange={(value) => updateField("jwtUserId", value)}
                    />
                    <TextField
                      label="name"
                      value={config.jwtName}
                      onChange={(value) => updateField("jwtName", value)}
                    />
                  </div>
                  <TextField
                    label="JWT Secret"
                    value={config.jwtSecret}
                    onChange={(value) => updateField("jwtSecret", value)}
                    type="password"
                  />
                  <TextField
                    label={t("widgetDemo.ttlMinutes")}
                    value={config.jwtTtlMinutes}
                    onChange={(value) => updateField("jwtTtlMinutes", value)}
                    type="number"
                  />
                </div>
              ) : null}
            </div>

            {/* 外观参数调试 */}
            <div className="space-y-4 border-t border-border pt-5">
              <div className="text-xs font-semibold tracking-wider text-muted-foreground uppercase">
                浮窗外观覆盖（可选）
              </div>
              <div className="grid grid-cols-2 gap-3">
                <SegmentedControl
                  label="浮窗位置"
                  value={config.customPosition || "right"}
                  onChange={(value) => updateField("customPosition", value)}
                  options={[
                    { label: "右下角", value: "right" },
                    { label: "左下角", value: "left" },
                  ]}
                />
                <TextField
                  label="窗口宽度"
                  placeholder="默认 380px"
                  value={config.customWidth}
                  onChange={(value) => updateField("customWidth", value)}
                />
              </div>
              <div className="space-y-1.5">
                <div className="text-xs font-medium text-foreground">主题色覆盖（留空跟随渠道配置）</div>
                <div className="flex flex-wrap items-center gap-2">
                  {THEME_SWATCHES.map((swatch) => {
                    const active = (config.customThemeColor || "") === swatch.value
                    return (
                      <button
                        key={swatch.label}
                        type="button"
                        onClick={() => updateField("customThemeColor", swatch.value)}
                        className={cn(
                          "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs transition",
                          active
                            ? "border-primary bg-primary/10 font-medium text-foreground"
                            : "border-border bg-card text-muted-foreground hover:text-foreground"
                        )}
                      >
                        <span
                          className="size-3 rounded-full border border-black/15"
                          style={{ backgroundColor: swatch.value || "#18181b" }}
                        />
                        {swatch.value ? swatch.label : "默认跟随渠道"}
                      </button>
                    )
                  })}
                </div>
              </div>
            </div>

            {/* 挂载与控制按钮 */}
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => void handleMount()}
                className="inline-flex items-center gap-1.5 rounded-md bg-foreground px-4 py-2 text-xs font-medium text-background transition hover:opacity-90"
              >
                {t("widgetDemo.mount")}
              </button>
              <button
                type="button"
                onClick={() => void handleOpenWidget()}
                className="inline-flex items-center gap-1.5 rounded-md border border-border bg-card px-3.5 py-2 text-xs font-medium text-foreground transition hover:bg-muted"
              >
                打开浮窗
              </button>
              <button
                type="button"
                onClick={() => window.AgentDeskWidget?.close()}
                className="inline-flex items-center gap-1.5 rounded-md border border-border bg-card px-3.5 py-2 text-xs font-medium text-foreground transition hover:bg-muted"
              >
                收起浮窗
              </button>
              <button
                type="button"
                onClick={() => {
                  removeMountedWidget()
                  setIsMounted(false)
                  setStatus(t("widgetDemo.unmounted"))
                }}
                className="inline-flex items-center gap-1.5 rounded-md border border-border bg-card px-3.5 py-2 text-xs font-medium text-destructive transition hover:bg-destructive/10"
              >
                {t("widgetDemo.unmount")}
              </button>
            </div>

            {/* 接入代码 */}
            <div className="space-y-2.5 border-t border-border pt-5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold tracking-wider text-muted-foreground uppercase">
                  {t("widgetDemo.snippetTitle")}
                </span>
                <button
                  type="button"
                  onClick={() => void handleCopySnippet()}
                  className="inline-flex items-center gap-1 rounded-md border border-border bg-card px-2.5 py-1 text-xs font-medium text-foreground transition hover:bg-muted"
                >
                  {snippetCopied ? (
                    <CheckIcon className="size-3.5 text-emerald-500" />
                  ) : (
                    <CopyIcon className="size-3.5" />
                  )}
                  {snippetCopied ? t("widgetDemo.copied") : t("widgetDemo.copyCode")}
                </button>
              </div>
              <pre className="overflow-x-auto rounded-lg bg-stone-950 p-4 text-xs leading-5 text-stone-100">
                <code>{snippet}</code>
              </pre>
            </div>

            {/* 直接访问客户对话 */}
            <div className="space-y-2.5 border-t border-border pt-5">
              <div className="text-xs font-semibold tracking-wider text-muted-foreground uppercase">
                {t("widgetDemo.directChat")}
              </div>
              <input
                readOnly
                value={latestDirectChatUrl || t("widgetDemo.directChatPlaceholder")}
                className="h-9 w-full rounded-md border border-input bg-card px-3 font-mono text-xs text-foreground outline-none"
              />
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={!config.channelId}
                  onClick={() => void handleCopyDirectUrl()}
                  className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-md border border-border bg-card px-3 py-2 text-xs font-medium text-foreground transition hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50"
                >
                  {copied ? <CheckIcon className="size-3.5 text-emerald-500" /> : <CopyIcon className="size-3.5" />}
                  {copied ? t("widgetDemo.copied") : t("widgetDemo.copy")}
                </button>
                <button
                  type="button"
                  disabled={!config.channelId}
                  onClick={() => void handleOpenDirectChat()}
                  className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-md bg-foreground px-3 py-2 text-xs font-medium text-background transition hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <ExternalLinkIcon className="size-3.5" />
                  {t("widgetDemo.openNewWindow")}
                </button>
              </div>
            </div>

            {generatedToken ? (
              <div className="space-y-2 border-t border-border pt-5">
                <div className="text-xs font-semibold tracking-wider text-muted-foreground uppercase">
                  {t("widgetDemo.currentToken")}
                </div>
                <textarea
                  readOnly
                  value={generatedToken}
                  className="h-24 w-full resize-none rounded-md border border-input bg-card p-3 font-mono text-xs text-foreground outline-none"
                />
              </div>
            ) : null}
          </div>
        </SheetContent>
      </Sheet>
    </div>
  )
}

function ProductCard({
  product,
  copied,
  onCopySku,
  onAsk,
}: {
  product: DemoProduct
  copied: boolean
  onCopySku: () => void
  onAsk: () => void
}) {
  const isOut = product.stock <= 0
  const isLow = !isOut && product.stock < product.safetyStock

  return (
    <article className="group flex flex-col overflow-hidden rounded-2xl border border-stone-200/80 bg-white transition duration-200 hover:-translate-y-0.5 hover:border-stone-300 hover:shadow-lg hover:shadow-stone-900/5 dark:border-stone-800 dark:bg-stone-900/70 dark:hover:border-stone-700">
      <div className="relative aspect-[4/3] overflow-hidden bg-[#F4F2EE] dark:bg-stone-900">
        {product.image ? (
          <img
            src={product.image}
            alt={product.name}
            className="size-full object-cover transition duration-500 group-hover:scale-[1.03]"
          />
        ) : (
          <div className="flex size-full flex-col items-center justify-center gap-2 bg-gradient-to-br from-[#F4F2EE] to-[#E8E4DC] p-6 text-center dark:from-stone-900 dark:to-stone-800/80">
            <div className="flex size-12 items-center justify-center rounded-2xl border border-stone-300/70 bg-white/80 text-stone-700 dark:border-stone-700 dark:bg-stone-950/60 dark:text-stone-300">
              <PackageIcon className="size-6" />
            </div>
            <span className="font-mono text-xs font-medium text-stone-500 dark:text-stone-400">
              {product.sku}
            </span>
            <span className="text-xs text-stone-500 dark:text-stone-400">原厂直供耗材配件</span>
          </div>
        )}

        <div className="absolute top-3 left-3 flex flex-wrap gap-1.5">
          {isOut ? (
            <span className="rounded-full bg-rose-600/95 px-2.5 py-0.5 text-[11px] font-medium text-white shadow-xs">
              暂时缺货 · 5天补仓
            </span>
          ) : isLow ? (
            <span className="rounded-full bg-amber-500/95 px-2.5 py-0.5 text-[11px] font-medium text-stone-950 shadow-xs">
              库存紧张 · 仅剩 {product.stock} 件
            </span>
          ) : (
            <span className="rounded-full bg-stone-950/80 px-2.5 py-0.5 text-[11px] font-medium text-white backdrop-blur-xs">
              现货 {product.stock} 件 · 当日发
            </span>
          )}
        </div>

        {product.promoBadge ? (
          <span className="absolute right-3 bottom-3 rounded-full bg-white/95 px-2.5 py-0.5 text-[11px] font-semibold text-amber-800 shadow-xs backdrop-blur-xs dark:bg-stone-950/90 dark:text-amber-300">
            {product.promoBadge}
          </span>
        ) : null}
      </div>

      <div className="flex flex-1 flex-col p-4 sm:p-5">
        <div className="flex items-center justify-between gap-2">
          <span className="text-[11px] font-medium text-stone-500 dark:text-stone-400">
            {product.categoryLabel}
          </span>
          <button
            type="button"
            onClick={onCopySku}
            className="inline-flex items-center gap-1 rounded bg-stone-100 px-1.5 py-0.5 font-mono text-[11px] text-stone-600 transition hover:bg-stone-200 dark:bg-stone-800 dark:text-stone-300"
            title="点击复制 SKU 编码"
          >
            {product.sku}
            {copied ? (
              <CheckIcon className="size-3 text-emerald-600" />
            ) : (
              <CopyIcon className="size-3 opacity-60" />
            )}
          </button>
        </div>

        <h3 className="mt-2 text-base font-semibold text-stone-950 dark:text-white">
          {product.name}
        </h3>
        <p className="mt-1 text-xs leading-5 text-stone-500 dark:text-stone-400">
          {product.subtitle}
        </p>

        <div className="mt-3 flex flex-wrap gap-1.5">
          {product.highlights.map((hl) => (
            <span
              key={hl}
              className="rounded-md bg-stone-100/90 px-2 py-0.5 text-[11px] text-stone-600 dark:bg-stone-800/80 dark:text-stone-300"
            >
              {hl}
            </span>
          ))}
        </div>

        <div className="mt-auto flex items-end justify-between gap-3 pt-5">
          <div>
            <div className="flex items-baseline gap-2">
              <span className="text-xl font-semibold tracking-tight text-stone-950 dark:text-white">
                {formatPrice(product.price)}
              </span>
              <span className="text-xs text-stone-400 line-through">
                {formatPrice(product.originalPrice)}
              </span>
            </div>
          </div>

          <button
            type="button"
            onClick={onAsk}
            className="inline-flex items-center gap-1.5 rounded-full bg-stone-950 px-3.5 py-2 text-xs font-medium text-white transition hover:bg-amber-700 dark:bg-white dark:text-stone-950 dark:hover:bg-amber-400"
          >
            <MessageCircleIcon className="size-3.5" />
            咨询这款
          </button>
        </div>
      </div>
    </article>
  )
}

function OrderDemoCard({
  order,
  copied,
  onCopyOrderNo,
  onTestOrder,
}: {
  order: DemoOrder
  copied: boolean
  onCopyOrderNo: () => void
  onTestOrder: () => void
}) {
  const statusBadgeClass: Record<DemoOrder["status"], string> = {
    paid: "bg-sky-50 text-sky-700 border-sky-200 dark:bg-sky-500/15 dark:text-sky-300 dark:border-sky-500/30",
    shipped:
      "bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-500/15 dark:text-emerald-300 dark:border-emerald-500/30",
    delayed:
      "bg-rose-50 text-rose-700 border-rose-200 dark:bg-rose-500/15 dark:text-rose-300 dark:border-rose-500/30",
    delivered_recent:
      "bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-500/15 dark:text-amber-300 dark:border-amber-500/30",
    delivered_expired:
      "bg-stone-100 text-stone-700 border-stone-200 dark:bg-stone-800 dark:text-stone-300 dark:border-stone-700",
    vip_b2b:
      "bg-violet-50 text-violet-700 border-violet-200 dark:bg-violet-500/15 dark:text-violet-300 dark:border-violet-500/30",
  }

  return (
    <div className="flex flex-col justify-between rounded-2xl border border-stone-200/90 bg-[#FAF9F6] p-4 transition hover:border-stone-300 sm:p-5 dark:border-stone-800 dark:bg-stone-900/70 dark:hover:border-stone-700">
      <div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
            <span className="font-mono text-xs font-semibold text-stone-950 sm:text-sm dark:text-white">
              {order.orderNo}
            </span>
            <span
              className={cn(
                "rounded-full border px-2 py-0.5 text-[11px] font-medium sm:px-2.5",
                statusBadgeClass[order.status]
              )}
            >
              {order.statusLabel}
            </span>
          </div>
          <span className="text-sm font-semibold text-stone-900 dark:text-stone-100">
            {formatPrice(order.amount)}
          </span>
        </div>

        <div className="mt-2.5 text-sm font-medium text-stone-800 dark:text-stone-200">
          {order.itemsSummary}
        </div>
        <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-stone-500 dark:text-stone-400">
          <span>下单人：{order.customerName}</span>
          <span className="font-mono">手机：{order.phone}</span>
        </div>
        <div className="mt-2 text-xs text-stone-600 dark:text-stone-300">{order.carrierNote}</div>
      </div>

      <div className="mt-4 flex flex-col items-stretch justify-between gap-2.5 border-t border-stone-200/80 pt-3.5 sm:flex-row sm:items-center sm:gap-2 dark:border-stone-800">
        <span className="text-[11px] font-medium text-amber-800 dark:text-amber-300">
          {order.scenarioTag}
        </span>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onCopyOrderNo}
            className="inline-flex flex-1 items-center justify-center gap-1 rounded-full border border-stone-300 bg-white px-3 py-2 text-xs font-medium text-stone-700 transition hover:bg-stone-100 sm:flex-none sm:py-1.5 dark:border-stone-700 dark:bg-stone-950 dark:text-stone-200"
          >
            {copied ? <CheckIcon className="size-3 text-emerald-600" /> : <CopyIcon className="size-3" />}
            复制单号
          </button>
          <button
            type="button"
            onClick={onTestOrder}
            className="inline-flex flex-1 items-center justify-center gap-1 rounded-full bg-stone-950 px-3.5 py-2 text-xs font-medium text-white transition hover:bg-amber-700 sm:flex-none sm:py-1.5 dark:bg-white dark:text-stone-950 dark:hover:bg-amber-400"
          >
            <MessageCircleIcon className="size-3" />
            用此单测试客服
          </button>
        </div>
      </div>
    </div>
  )
}

function ServicePillar({
  icon,
  title,
  desc,
}: {
  icon: React.ReactNode
  title: string
  desc: string
}) {
  return (
    <div className="rounded-2xl border border-stone-200/80 bg-white p-3.5 sm:p-5 dark:border-stone-800 dark:bg-stone-900/60">
      <div className="flex size-9 items-center justify-center rounded-xl bg-amber-50 sm:size-10 dark:bg-amber-500/15">
        {icon}
      </div>
      <h3 className="mt-3 text-xs font-semibold text-stone-950 sm:mt-3.5 sm:text-sm dark:text-white">
        {title}
      </h3>
      <p className="mt-1 text-[11px] leading-4.5 text-stone-500 sm:mt-1.5 sm:text-xs sm:leading-5 dark:text-stone-400">
        {desc}
      </p>
    </div>
  )
}

function TextField({
  label,
  value,
  onChange,
  type = "text",
  placeholder,
}: {
  label: string
  value?: string
  onChange: (value: string) => void
  type?: string
  placeholder?: string
}) {
  return (
    <label className="grid gap-1.5 text-xs">
      <span className="font-medium text-foreground">{label}</span>
      <input
        type={type}
        value={value || ""}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value)}
        className="h-9 rounded-md border border-input bg-card px-3 text-sm text-foreground outline-none focus:border-ring"
      />
    </label>
  )
}

function SegmentedControl<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string
  value: T
  options: Array<{ label: string; value: T }>
  onChange: (value: T) => void
}) {
  return (
    <div className="grid gap-1.5 text-xs">
      <div className="font-medium text-foreground">{label}</div>
      <div className="grid grid-cols-2 rounded-md border border-border bg-muted p-0.5">
        {options.map((option) => (
          <button
            key={option.value}
            type="button"
            onClick={() => onChange(option.value)}
            className={cn(
              "rounded px-2.5 py-1.5 text-xs font-medium transition",
              option.value === value
                ? "bg-card text-foreground shadow-xs"
                : "text-muted-foreground hover:text-foreground"
            )}
          >
            {option.label}
          </button>
        ))}
      </div>
    </div>
  )
}
