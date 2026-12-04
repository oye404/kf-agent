import { loginWithPassword } from "@/lib/api/auth"
import { request } from "@/lib/api/client"
import { type AuthSession, writeSession } from "@/lib/auth"

export type SupportUser = {
  id: number
  name: string
  email: string
  userType: string
}

export async function loginSupportCustomer(payload: { email: string; password: string }) {
  return loginWithPassword({ username: payload.email, password: payload.password })
}

export async function registerSupportCustomer(payload: { name: string; email: string; password: string }) {
  const session = await request<AuthSession>("/api/support/auth/register", {
    method: "POST",
    skipAuth: true,
    body: JSON.stringify(payload),
  })
  writeSession(session)
  return session
}

export function fetchSupportMe() {
  return request<SupportUser>("/api/support/me")
}
