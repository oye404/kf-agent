import assert from "node:assert/strict"
import test from "node:test"
import ts from "typescript"
import { readFile } from "node:fs/promises"
import vm from "node:vm"

async function transpileLoad(relativePath, overrides) {
  const source = await readFile(new URL(relativePath, import.meta.url), "utf8")
  const compiled = ts.transpileModule(source, {
    compilerOptions: {
      target: ts.ScriptTarget.ES2017,
      module: ts.ModuleKind.CommonJS,
    },
    fileName: relativePath,
  })
  const sandbox = {
    exports: {},
    module: { exports: {} },
    require: (id) => {
      if (id in overrides) {
        return overrides[id]
      }
      throw new Error(`unexpected import ${id}`)
    },
  }
  sandbox.exports = sandbox.module.exports
  vm.runInNewContext(compiled.outputText, sandbox)
  return sandbox.module.exports
}

async function loadMessagesModule() {
  const [enUS, zhCN] = await Promise.all([
    readFile(new URL("../messages/en-US.json", import.meta.url), "utf8"),
    readFile(new URL("../messages/zh-CN.json", import.meta.url), "utf8"),
  ])
  return transpileLoad("../i18n/messages.ts", {
    "@/i18n/config": { DEFAULT_LOCALE: "zh-CN" },
    "@/messages/en-US.json": JSON.parse(enUS),
    "@/messages/zh-CN.json": JSON.parse(zhCN),
  })
}

async function loadModule() {
  const messages = await loadMessagesModule()
  return transpileLoad("./notification-i18n.ts", {
    "@/i18n/config": {
      DEFAULT_LOCALE: "zh-CN",
      normalizeLocale: (value) =>
        value === "zh-CN" || value === "en-US" ? value : "zh-CN",
    },
    "@/i18n/messages": messages,
  })
}

test("localizes realtime ticket assignment notification to English", async () => {
  const { localizeNotificationItem } = await loadModule()

  const result = localizeNotificationItem(
    {
      id: 1,
      recipientUserId: 2,
      title: "\u5de5\u5355\u6307\u6d3e\u63d0\u9192",
      content: "\u5de5\u5355 TK-100 \u5df2\u6307\u6d3e\u7ed9\u4f60\nCannot sign in\n\u6307\u6d3e\u539f\u56e0: urgent",
      notificationType: "ticket_assigned",
      bizType: "ticket",
      bizId: 100,
      actionUrl: "/dashboard/tickets?ticketId=100",
    },
    "en-US"
  )

  assert.equal(result.title, "Ticket assigned")
  assert.equal(
    result.content,
    "Ticket TK-100 has been assigned to you.\nCannot sign in\nAssignment reason: urgent"
  )
})
