import type { Metadata } from "next"

import { SupportWidgetDemo } from "@/components/support-chat/widget-demo"

export const metadata: Metadata = {
  title: "栖光生活 LUMIHOME · 官方商城（AI 客服演示）",
  description: "品质生活智能小家电官方商城演示站，内置售前顾问、售后履约与 VIP 专属 AI 客服浮窗。",
}

export default function Page() {
  return <SupportWidgetDemo />
}
