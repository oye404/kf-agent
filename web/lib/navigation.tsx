import {
  BookOpenIcon,
  BotIcon,
  ClipboardListIcon,
  ContactRoundIcon,
  CpuIcon,
  GlobeIcon,
  LayoutDashboardIcon,
  MessageSquareMoreIcon,
  MessagesSquareIcon,
  PlugZapIcon,
  Settings2Icon,
  ShieldCheckIcon,
  TicketCheckIcon,
  UserCogIcon,
  UsersIcon,
} from "lucide-react"
import type { ReactNode } from "react"

/** Keep in sync with backend internal/pkg/constants/auth.go RoleCodeSuperAdmin. */
export const DASHBOARD_ROLE_SUPER_ADMIN = "super_admin"

export type DashboardNavMenuItem = {
  title: string
  titleKey: string
  url: string
  icon: ReactNode
}

export type DashboardNavItemConfig = Omit<DashboardNavMenuItem, "title"> & {
  /**
   * Keep in sync with backend Permission.Code. Missing value means any signed-in
   * admin can see the module.
   */
  requiredPermission?: string
}

export type DashboardNavSectionConfig = {
  titleKey: string
  icon: ReactNode
  items: DashboardNavItemConfig[]
}

function navItemVisible(
  item: DashboardNavItemConfig,
  superAdmin: boolean,
  permissionSet: Set<string>,
): boolean {
  if (superAdmin) {
    return true
  }
  if (!item.requiredPermission) {
    return true
  }
  return permissionSet.has(item.requiredPermission)
}

export function filterDashboardNavForSession(
  permissions: readonly string[] | undefined,
  roles: readonly string[] | undefined,
): { titleKey: string; icon: ReactNode; items: DashboardNavMenuItem[] }[] {
  const superAdmin = roles?.includes(DASHBOARD_ROLE_SUPER_ADMIN) ?? false
  const permissionSet = new Set(permissions ?? [])
  return dashboardNavSections
    .map((section) => ({
      titleKey: section.titleKey,
      icon: section.icon,
      items: section.items
        .filter((item) => navItemVisible(item, superAdmin, permissionSet))
        .map(({ titleKey, url, icon }) => ({ title: titleKey, titleKey, url, icon })),
    }))
    .filter((section) => section.items.length > 0)
}

export function filterDashboardSecondaryNavForSession(
  permissions: readonly string[] | undefined,
  roles: readonly string[] | undefined,
): DashboardNavMenuItem[] {
  const superAdmin = roles?.includes(DASHBOARD_ROLE_SUPER_ADMIN) ?? false
  const permissionSet = new Set(permissions ?? [])
  return dashboardSecondaryNav
    .filter((item) => navItemVisible(item, superAdmin, permissionSet))
    .map(({ titleKey, url, icon }) => ({ title: titleKey, titleKey, url, icon }))
}

/**
 * 面向中小企业经营视角的精简导航结构（4 大分组 · 14 项核心功能）：
 * - 去掉与「客服工作台」重复的 /dashboard/conversations
 * - 隐藏研发运维向的 /dashboard/permissions 与空置的 /dashboard/ai-workflows
 * - 放出高价值的「客户档案」（内含企业客户 Tab）并合并「话术与标签」
 */
export const dashboardNavSections: DashboardNavSectionConfig[] = [
  {
    titleKey: "nav.receptionCenter",
    icon: <LayoutDashboardIcon />,
    items: [
      {
        titleKey: "nav.overview",
        url: "/dashboard",
        icon: <LayoutDashboardIcon />,
      },
      {
        titleKey: "nav.conversationMonitor",
        url: "/dashboard/conversation-monitor",
        icon: <MessagesSquareIcon />,
        requiredPermission: "conversation.view",
      },
      {
        titleKey: "nav.tickets",
        url: "/dashboard/tickets",
        icon: <TicketCheckIcon />,
        requiredPermission: "ticket.view",
      },
      {
        titleKey: "nav.customers",
        url: "/dashboard/customers",
        icon: <ContactRoundIcon />,
        requiredPermission: "customer.view",
      },
    ],
  },
  {
    titleKey: "nav.aiCapabilities",
    icon: <BotIcon />,
    items: [
      {
        titleKey: "nav.aiAgents",
        url: "/dashboard/ai-agents",
        icon: <BotIcon />,
        requiredPermission: "aiAgent.view",
      },
      {
        titleKey: "nav.knowledge",
        url: "/dashboard/knowledge",
        icon: <BookOpenIcon />,
        requiredPermission: "knowledgeBase.view",
      },
      {
        titleKey: "nav.skillDefinition",
        url: "/dashboard/skill-definition",
        icon: <ClipboardListIcon />,
        requiredPermission: "skillDefinition.view",
      },
      {
        titleKey: "nav.mcp",
        url: "/dashboard/mcp",
        icon: <PlugZapIcon />,
        requiredPermission: "mcp.view",
      },
    ],
  },
  {
    titleKey: "nav.agentConfig",
    icon: <UserCogIcon />,
    items: [
      {
        titleKey: "nav.channels",
        url: "/dashboard/channels",
        icon: <GlobeIcon />,
        requiredPermission: "channel.view",
      },
      {
        titleKey: "nav.agents",
        url: "/dashboard/agents",
        icon: <UserCogIcon />,
        requiredPermission: "agent.view",
      },
      {
        titleKey: "nav.quickReplies",
        url: "/dashboard/quick-replies",
        icon: <MessageSquareMoreIcon />,
        requiredPermission: "quickReply.view",
      },
    ],
  },
  {
    titleKey: "nav.system",
    icon: <Settings2Icon />,
    items: [
      {
        titleKey: "nav.users",
        url: "/dashboard/users",
        icon: <UsersIcon />,
        requiredPermission: "user.view",
      },
      {
        titleKey: "nav.roles",
        url: "/dashboard/roles",
        icon: <ShieldCheckIcon />,
        requiredPermission: "role.view",
      },
      {
        titleKey: "nav.aiConfigs",
        url: "/dashboard/ai-configs",
        icon: <CpuIcon />,
        requiredPermission: "aiConfig.view",
      },
    ],
  },
]

export const dashboardSecondaryNav: DashboardNavItemConfig[] = []

/** 隐藏路由仍保留直接访问时的面包屑标题映射 */
const EXTRA_ROUTE_TITLES: Record<string, string> = {
  "/dashboard/companies": "nav.companies",
  "/dashboard/tags": "nav.tags",
  "/dashboard/conversations": "nav.conversations",
  "/dashboard/ai-workflows": "nav.workflows",
  "/dashboard/permissions": "nav.permissions",
  "/dashboard/notifications": "nav.notifications",
}

export function getPageTitle(pathname: string): string {
  return getPageTitleKey(pathname)
}

export function getPageTitleKey(pathname: string): string {
  let matchedTitle = "nav.dashboardHome"
  let longestMatch = 0

  for (const section of dashboardNavSections) {
    for (const item of section.items) {
      if (pathname === item.url || pathname.startsWith(item.url + "/")) {
        const matchLength = item.url.length
        if (matchLength > longestMatch) {
          longestMatch = matchLength
          matchedTitle = item.titleKey
        }
      }
    }
  }

  for (const item of dashboardSecondaryNav) {
    if (pathname === item.url || pathname.startsWith(item.url + "/")) {
      const matchLength = item.url.length
      if (matchLength > longestMatch) {
        longestMatch = matchLength
        matchedTitle = item.titleKey
      }
    }
  }

  for (const [url, titleKey] of Object.entries(EXTRA_ROUTE_TITLES)) {
    if (pathname === url || pathname.startsWith(url + "/")) {
      if (url.length > longestMatch) {
        longestMatch = url.length
        matchedTitle = titleKey
      }
    }
  }

  return matchedTitle
}
