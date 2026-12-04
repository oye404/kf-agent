"use client"

import Image from "next/image"
import Link from "next/link"
import { useRouter, useSearchParams } from "next/navigation"
import { startTransition, useEffect, useState } from "react"
import { toast } from "sonner"

import { useAuth } from "@/components/auth-provider"
import { loginWithPassword } from "@/lib/api/auth"
import { fetchPublicConfig, type PublicConfig } from "@/lib/api/config"
import { useI18n } from "@/i18n/provider"
import { cn } from "@/lib/utils"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"
import {
  Field,
  FieldDescription,
  FieldGroup,
  FieldLabel,
  FieldSeparator,
} from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { EyeIcon, EyeOffIcon, KeyRoundIcon, Loader2Icon, TriangleAlertIcon } from "lucide-react"

function detectWxWorkEnvironment() {
  if (typeof navigator === "undefined") {
    return false
  }
  const userAgent = navigator.userAgent.toLowerCase()
  return userAgent.includes("wxwork")
}

export function LoginForm({
  className,
  ...props
}: React.ComponentProps<"div">) {
  const t = useI18n()
  const router = useRouter()
  const searchParams = useSearchParams()
  const { session, ready } = useAuth()
  const [isPending, setIsPending] = useState(false)
  const [isWxWorkEnv, setIsWxWorkEnv] = useState(false)
  const [showPassword, setShowPassword] = useState(false)
  const [publicConfig, setPublicConfig] = useState<PublicConfig | null>(null)
  const [publicConfigError, setPublicConfigError] = useState<string | null>(null)
  const nextPath = searchParams.get("next")
  const wxworkError = searchParams.get("wxworkError")
  const oidcError = searchParams.get("oidcError")
  const redirectPath =
    nextPath && nextPath.startsWith("/") ? nextPath : "/dashboard"
  const enabledProviderCount =
    Number(publicConfig?.wxworkEnabled) + Number(publicConfig?.oidcEnabled)
  const isPasswordLoginEnabled = publicConfig?.passwordLoginEnabled !== false

  // Redirect-only mode: when OIDC is the only login transport, skip the
  // chooser and go straight to the provider. Suppressed while the session
  // probe is in flight (an already-signed-in visitor goes to their
  // destination instead of the IdP), in WxWork-only environments, and when
  // the provider bounced back with ?oidcError= - otherwise this would loop.
  const shouldRedirectToOIDC = Boolean(
    ready &&
      !session &&
      publicConfig &&
      publicConfig.oidcEnabled &&
      !publicConfig.passwordLoginEnabled &&
      !publicConfig.wxworkEnabled &&
      !oidcError,
  )

  useEffect(() => {
    if (!shouldRedirectToOIDC) {
      return
    }
    window.location.href = `/api/auth/oidc_login?next=${encodeURIComponent(redirectPath)}`
  }, [shouldRedirectToOIDC, redirectPath])

  useEffect(() => {
    if (session) {
      router.replace(redirectPath)
    }
  }, [redirectPath, router, session])

  useEffect(() => {
    if (wxworkError) {
      toast.error(wxworkError)
    }
  }, [wxworkError])

  useEffect(() => {
    if (oidcError) {
      toast.error(oidcError)
    }
  }, [oidcError])

  useEffect(() => {
    setIsWxWorkEnv(detectWxWorkEnvironment())
  }, [])

  useEffect(() => {
    let cancelled = false

    void fetchPublicConfig()
      .then((options) => {
        if (!cancelled) {
          setPublicConfig(options)
          setPublicConfigError(null)
        }
      })
      .catch((error) => {
        if (!cancelled) {
          setPublicConfig(null)
          setPublicConfigError(error instanceof Error ? error.message : "")
        }
      })

    return () => {
      cancelled = true
    }
  }, [])

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!isPasswordLoginEnabled) {
      return
    }
    const formData = new FormData(event.currentTarget)
    const username = formData.get("username")?.toString().trim() ?? ""
    const password = formData.get("password")?.toString() ?? ""

    setIsPending(true)

    try {
      await loginWithPassword({ username, password })
      toast.success(t("auth.loginSuccess"))
      startTransition(() => {
        router.push(redirectPath)
      })
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t("auth.loginFailed"))
    } finally {
      setIsPending(false)
    }
  }

  if (publicConfigError) {
    return (
      <div className={cn("flex flex-col gap-6", className)} {...props}>
        <Card className="overflow-hidden p-0">
          <CardContent className="flex min-h-80 flex-col items-center justify-center gap-3 p-8 text-center">
            <TriangleAlertIcon className="size-8 text-destructive" />
            <div className="space-y-1">
              <h1 className="text-lg font-semibold">{t("auth.optionsLoadFailed")}</h1>
              <p className="text-sm text-muted-foreground">
                {publicConfigError || t("api.requestFailed")}
              </p>
            </div>
          </CardContent>
        </Card>
      </div>
    )
  }

  if (!publicConfig) {
    return (
      <div className={cn("flex flex-col gap-6", className)} {...props}>
        <Card className="overflow-hidden p-0">
          <CardContent className="flex min-h-80 flex-col items-center justify-center gap-3 p-8 text-center">
            <Loader2Icon className="size-7 animate-spin text-muted-foreground" />
            <p className="text-sm text-muted-foreground">{t("auth.loadingOptions")}</p>
          </CardContent>
        </Card>
      </div>
    )
  }

  if (shouldRedirectToOIDC) {
    return (
      <div className={cn("flex flex-col gap-6", className)} {...props}>
        <Card className="overflow-hidden p-0">
          <CardContent className="flex min-h-80 flex-col items-center justify-center gap-3 p-8 text-center">
            <Loader2Icon className="size-7 animate-spin text-muted-foreground" />
            <p className="text-sm text-muted-foreground">{t("auth.redirectingToOidc")}</p>
          </CardContent>
        </Card>
      </div>
    )
  }

  return (
    <div
      className={cn("flex flex-col gap-6", className)}
      {...props}
    >
      <Card className="overflow-hidden rounded-2xl border-border/80 bg-card p-0 shadow-xl shadow-stone-950/5 dark:shadow-black/30">
        <CardContent className="p-0">
          <form className="p-7 md:p-9" onSubmit={handleSubmit}>
            <FieldGroup>
              <div className="flex flex-col gap-1.5 text-left">
                <span className="text-xs font-semibold tracking-[0.16em] text-primary uppercase">
                  MANAGEMENT CONSOLE
                </span>
                <h1 className="text-2xl font-semibold tracking-tight">{t("auth.welcome")}</h1>
                <p className="text-sm text-muted-foreground">
                  {t("auth.loginDescription", { brand: publicConfig.companyName || "栖光生活 AI 客服平台" })}
                </p>
              </div>
              {isPasswordLoginEnabled ? (
                <>
                  <Field>
                    <FieldLabel htmlFor="username">{t("auth.username")}</FieldLabel>
                    <Input
                      id="username"
                      name="username"
                      placeholder={t("auth.usernamePlaceholder")}
                      autoComplete="username"
                      required
                    />
                  </Field>
                  <Field>
                    <div className="flex items-center">
                      <FieldLabel htmlFor="password">{t("auth.password")}</FieldLabel>
                      <a
                        href="#"
                        className="ml-auto text-sm underline-offset-2 hover:underline"
                      >
                        {t("auth.forgotPassword")}
                      </a>
                    </div>
                    <div className="relative">
                      <Input
                        id="password"
                        name="password"
                        type={showPassword ? "text" : "password"}
                        placeholder={t("auth.passwordPlaceholder")}
                        autoComplete="current-password"
                        required
                        className="pr-10 [&::-ms-reveal]:hidden"
                      />
                      <button
                        type="button"
                        aria-label={showPassword ? t("auth.hidePassword") : t("auth.showPassword")}
                        aria-pressed={showPassword}
                        onClick={() => setShowPassword((value) => !value)}
                        className="absolute inset-y-0 right-0 flex items-center px-3 text-muted-foreground transition-colors hover:text-foreground"
                      >
                        {showPassword ? (
                          <EyeOffIcon className="size-4" />
                        ) : (
                          <EyeIcon className="size-4" />
                        )}
                      </button>
                    </div>
                  </Field>
                  <Field>
                    <Button
                      type="submit"
                      disabled={isPending}
                      className="h-10 w-full rounded-xl bg-stone-950 text-sm font-medium text-white hover:bg-stone-800 dark:bg-amber-500 dark:text-stone-950 dark:hover:bg-amber-400"
                    >
                      {isPending ? t("auth.signingIn") : t("auth.signIn")}
                    </Button>
                  </Field>
                </>
              ) : null}
              {enabledProviderCount > 0 ? (
                <>
                  {isPasswordLoginEnabled ? (
                    <FieldSeparator className="*:data-[slot=field-separator-content]:bg-card">
                      {t("auth.continueWith")}
                    </FieldSeparator>
                  ) : null}
                  <Field
                    className={cn(
                      "grid gap-4",
                      enabledProviderCount === 1 || !isPasswordLoginEnabled ? "grid-cols-1" : "grid-cols-2"
                    )}
                  >
                    {publicConfig.wxworkEnabled ? (
                      <Button
                        type="button"
                        variant="outline"
                        aria-label={t("auth.wxworkSignIn")}
                        onClick={() => {
                          const path = isWxWorkEnv
                            ? "/api/auth/wxwork_login"
                            : "/api/auth/wxwork_qr_login"
                          window.location.href = `${path}?next=${encodeURIComponent(redirectPath)}`
                        }}
                      >
                        <Image
                          src="/images/wxwork.svg"
                          alt=""
                          width={16}
                          height={16}
                          className="size-4 shrink-0"
                        />
                        <span>{t("auth.wxworkSignIn")}</span>
                      </Button>
                    ) : null}
                    {publicConfig.oidcEnabled ? (
                      <Button
                        type="button"
                        variant="outline"
                        aria-label={t("auth.oidcSignIn")}
                        onClick={() => {
                          window.location.href = `/api/auth/oidc_login?next=${encodeURIComponent(redirectPath)}`
                        }}
                      >
                        <KeyRoundIcon className="size-4 shrink-0" />
                        <span>{t("auth.oidcSignIn")}</span>
                      </Button>
                    ) : null}
                  </Field>
                </>
              ) : null}
              {/* <FieldDescription className="text-center">
                {t("auth.noAccount")} <a href="#">{t("auth.signUp")}</a>
              </FieldDescription> */}
            </FieldGroup>
          </form>
        </CardContent>
      </Card>
      <FieldDescription className="px-6 text-center">
        {t("auth.termsPrefix")}{" "}
        <Link href="/legal/terms" target="_blank" rel="noreferrer">
          {t("auth.termsOfService")}
        </Link>{" "}
        {t("auth.termsJoiner")}{" "}
        <Link href="/legal/privacy" target="_blank" rel="noreferrer">
          {t("auth.privacyPolicy")}
        </Link>
        .
      </FieldDescription>
    </div>
  )
}
