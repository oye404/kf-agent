"use client"

import {
  ArrowUpRightIcon,
  BellIcon,
  KeyRoundIcon,
  LogOutIcon,
  StoreIcon,
  UserIcon,
} from "lucide-react"
import Link from "next/link"
import { usePathname, useRouter } from "next/navigation"
import { useState } from "react"

import { useAuth } from "@/components/auth-provider"
import { ChangePasswordDialog } from "@/components/change-password-dialog"
import { useNotifications } from "@/components/notification-provider"
import { PaletteToggle } from "@/components/palette-toggle"
import { RealtimeConnectionStatus } from "@/components/realtime-connection-status"
import { ThemeToggle } from "@/components/theme-toggle"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Separator } from "@/components/ui/separator"
import { WorkspaceSwitcher } from "@/components/workspace-switcher"
import { useI18n } from "@/i18n/provider"
import { useAgentConversationsStore } from "@/lib/stores/agent-conversations"

export function WorkbenchHeader() {
  const t = useI18n()
  const pathname = usePathname()
  const realtimeStatus = useAgentConversationsStore((state) => state.realtimeStatus)
  const isTickets = pathname?.startsWith("/workbench/tickets")
  const pageTitle = isTickets ? t("nav.tickets") : t("nav.conversations")

  return (
    <header className="sticky top-0 z-20 flex h-(--header-height) shrink-0 items-center border-b border-border/80 bg-background/85 backdrop-blur-md">
      <div className="relative flex w-full min-w-0 items-center justify-between gap-3 px-4 lg:px-6">
        {/* 左侧：页面标题 + 实时连接状态 */}
        <div className="flex min-w-0 items-center gap-2.5">
          <span className="truncate text-sm font-semibold tracking-tight text-foreground">
            {pageTitle}
          </span>
          <div className="hidden sm:block">
            <RealtimeConnectionStatus status={realtimeStatus} compact />
          </div>
        </div>

        {/* 中央：与管理后台完全一致的工作区切换胶囊 */}
        <div className="hidden md:flex md:items-center md:justify-center lg:absolute lg:left-1/2 lg:-translate-x-1/2">
          <WorkspaceSwitcher currentWorkspace="workbench" variant="header" />
        </div>

        {/* 右侧：演示商城 + 换肤 + 用户菜单 */}
        <div className="flex shrink-0 items-center justify-end gap-2">
          <div className="md:hidden">
            <WorkspaceSwitcher currentWorkspace="workbench" variant="header" />
          </div>
          <Link
            href="/support/demo?channelId=web-presale"
            target="_blank"
            rel="noreferrer"
            className="hidden items-center gap-1.5 rounded-full border border-border bg-card px-3 py-1.5 text-xs font-medium text-foreground shadow-2xs transition hover:border-primary/40 hover:bg-accent sm:inline-flex"
          >
            <StoreIcon className="size-3.5 text-primary" />
            <span>演示商城</span>
            <ArrowUpRightIcon className="size-3 text-muted-foreground" />
          </Link>
          <Separator orientation="vertical" className="mx-0.5 hidden h-4 sm:block" />
          <PaletteToggle />
          <ThemeToggle />
          <WorkbenchUserMenu />
        </div>
      </div>
    </header>
  )
}

function WorkbenchUserMenu() {
  const t = useI18n()
  const router = useRouter()
  const { session, signOut } = useAuth()
  const { unreadCount } = useNotifications()
  const [changePasswordOpen, setChangePasswordOpen] = useState(false)
  const user = {
    name: session?.user.nickname || session?.user.username || t("common.notSignedIn"),
    email: session?.user.username || t("common.guest"),
    avatar: session?.user.avatar || "",
  }
  const fallback = user.name.slice(0, 1).toUpperCase() || "U"

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger
          render={
            <Button
              variant="ghost"
              size="icon"
              className="relative size-9 rounded-full"
              aria-label={user.name}
            />
          }
        >
          <Avatar className="size-8">
            <AvatarImage src={user.avatar} alt={user.name} />
            <AvatarFallback>
              {fallback || <UserIcon className="size-4" />}
            </AvatarFallback>
          </Avatar>
        </DropdownMenuTrigger>
        <DropdownMenuContent className="min-w-56" align="end" sideOffset={8}>
          <DropdownMenuGroup>
            <DropdownMenuLabel className="p-0 font-normal">
              <div className="flex items-center gap-2 px-1 py-1.5 text-left text-sm">
                <Avatar className="size-8">
                  <AvatarImage src={user.avatar} alt={user.name} />
                  <AvatarFallback>{fallback}</AvatarFallback>
                </Avatar>
                <div className="grid flex-1 text-left text-sm leading-tight">
                  <span className="truncate font-medium">{user.name}</span>
                  <span className="truncate text-xs text-muted-foreground">
                    {user.email}
                  </span>
                </div>
              </div>
            </DropdownMenuLabel>
          </DropdownMenuGroup>
          <DropdownMenuSeparator />
          <DropdownMenuGroup>
            <DropdownMenuItem
              onClick={() => {
                router.push("/dashboard/notifications")
              }}
              className="gap-2"
            >
              <BellIcon />
              <span className="flex-1">{t("nav.notifications")}</span>
              {unreadCount > 0 ? (
                <Badge className="h-5 min-w-5 px-1.5">
                  {unreadCount > 99 ? "99+" : unreadCount}
                </Badge>
              ) : null}
            </DropdownMenuItem>
            <DropdownMenuItem
              onClick={() => {
                setChangePasswordOpen(true)
              }}
            >
              <KeyRoundIcon />
              {t("nav.changePassword")}
            </DropdownMenuItem>
          </DropdownMenuGroup>
          <DropdownMenuSeparator />
          <DropdownMenuItem
            onClick={() => {
              void signOut()
            }}
          >
            <LogOutIcon />
            {t("nav.signOut")}
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <ChangePasswordDialog
        open={changePasswordOpen}
        onOpenChange={setChangePasswordOpen}
        onSuccess={signOut}
      />
    </>
  )
}
