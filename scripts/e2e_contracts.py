#!/usr/bin/env python3
"""End-to-end contract smoke against a running kf-agent.

Exercises the two paths that a unit test cannot prove on its own — the visitor
session/chat flow over real HTTP and the workflow publish → run → audit flow —
and checks the *shape* the browser actually reads, not just the status code.

Usage::

    uv run python scripts/e2e_contracts.py --base-url http://127.0.0.1:8000 \
        --username admin --password 'KfAgent@2026'

Exit code 0 means every check passed.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid

FAILURES: list[str] = []


def check(label: str, condition: bool, detail: object = "") -> None:
    if condition:
        print(f"  ok   {label}")
        return
    FAILURES.append(label)
    print(f"  FAIL {label}  {detail}")


class Client:
    def __init__(self, base_url: str) -> None:
        self.base = base_url.rstrip("/")
        self.token = ""

    def call(self, method, path, body=None, headers=None, files=None, timeout=120):
        hdrs = dict(headers or {})
        data = None
        if files is not None:
            boundary = "----e2e" + uuid.uuid4().hex
            chunks: list[bytes] = []
            for name, value in (body or {}).items():
                chunks.append(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
                )
            for name, (filename, content, ctype) in files.items():
                chunks.append(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
                    f'filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n'.encode()
                )
                chunks.append(content + b"\r\n")
            chunks.append(f"--{boundary}--\r\n".encode())
            data = b"".join(chunks)
            hdrs["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        elif body is not None:
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        if self.token:
            hdrs.setdefault("Authorization", f"Bearer {self.token}")
        request = urllib.request.Request(self.base + path, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return {"success": False, "httpStatus": exc.code, "body": exc.read().decode()[:300]}

    def login(self, username: str, password: str) -> bool:
        result = self.call("POST", "/api/auth/login", {"username": username, "password": password})
        self.token = (result.get("data") or {}).get("accessToken", "")
        return bool(self.token)


DEFINITION = {
    "nodes": [
        {"id": "start", "type": "start", "data": {"config": {}}},
        {"id": "llm", "type": "llm_reply", "data": {"config": {}}},
        {"id": "end", "type": "reply", "data": {"config": {}}},
    ],
    "edges": [
        {"sourceNodeID": "start", "targetNodeID": "llm"},
        {"sourceNodeID": "llm", "targetNodeID": "end"},
    ],
}


def visitor_flow(client: Client) -> None:
    admin_token = client.token
    print("visitor session")
    guest = f"e2e-{uuid.uuid4().hex[:10]}"
    exchanged = client.call(
        "POST",
        "/api/customer/session_exchange",
        headers={
            "X-Channel-Id": "web",
            "X-External-Id": guest,
            "X-External-Name": "%E5%86%92%E7%83%9F%E5%AE%A2%E6%88%B7",
        },
    )
    check("session_exchange returns a widget session", bool(exchanged.get("success")), exchanged)
    data = exchanged.get("data") or {}
    check("session has customerSessionToken", bool(data.get("customerSessionToken")), data)
    check("session has identityKey", data.get("identityKey") == f"guest:{guest}", data.get("identityKey"))
    check("session carries the customer", bool((data.get("customer") or {}).get("id")), data)

    client.token = data.get("customerSessionToken", "")
    conversation = client.call("POST", "/api/conversation/create_or_match")
    conv = conversation.get("data") or {}
    check("create_or_match returns ImConversation", bool(conv.get("id")), conversation)
    check("ImConversation has read cursors",
          "customerLastReadMessageId" in conv and "agentLastReadMessageId" in conv, list(conv))

    # 访客端点自 2026-11 收口：不带令牌的读写必须被 100401 拒绝。
    saved_token = client.token
    client.token = ""
    denied_send = client.call(
        "POST",
        "/api/message/send",
        {"conversationId": conv.get("id"), "messageType": "text", "content": "x"},
    )
    check("unauthenticated send is rejected with 100401",
          denied_send.get("success") is False and denied_send.get("errorCode") == 100401,
          denied_send)
    denied_list = client.call("GET", f"/api/message/list?conversationId={conv.get('id')}")
    check("unauthenticated list is rejected with 100401",
          denied_list.get("success") is False and denied_list.get("errorCode") == 100401,
          denied_list)
    client.token = saved_token

    print("visitor chat")
    sent = client.call(
        "POST",
        "/api/message/send",
        {
            "conversationId": conv.get("id"),
            "messageType": "html",
            "content": "<p>e2e 契约检查</p>",
            "clientMsgId": f"e2e_{uuid.uuid4().hex[:8]}",
        },
    )
    message = sent.get("data") or {}
    check("send returns the ImMessage", bool(message.get("id")), sent)
    check("ImMessage is camelCase", "conversationId" in message and "sendStatus" in message, list(message))

    rows: list[dict] = []
    for _ in range(30):
        page = client.call(
            "GET", f"/api/message/list?conversationId={conv.get('id')}&limit=20"
        )
        payload = page.get("data") or {}
        rows = payload.get("results") or []
        if "results" in payload and "hasMore" in payload and any(r["senderType"] == "ai" for r in rows):
            break
        time.sleep(1)
    check("message list is a CursorResult",
          {"results", "cursor", "hasMore"} <= set((page.get("data") or {}).keys()), list(page.get("data") or {}))
    check("AI reply reached the list", any(r["senderType"] == "ai" for r in rows),
          [r["senderType"] for r in rows])
    check("rows carry senderName", all(r.get("senderName") for r in rows), rows[:2])

    if rows:
        read = client.call(
            "POST", "/api/message/read",
            {"conversationId": conv.get("id"), "messageId": rows[-1]["id"]},
        )
        check("read accepts the camelCase body", bool(read.get("success")), read)

    asset = client.call(
        "POST", "/api/message/upload_image",
        body={"conversationId": conv.get("id")},
        files={"file": ("e2e.png", b"\x89PNG\r\n\x1a\n e2e", "image/png")},
    )
    asset_data = asset.get("data") or {}
    check("upload returns ImAsset", bool(asset_data.get("assetId")), asset)
    check("ImAsset has fileSize/storageKey",
          asset_data.get("fileSize", 0) > 0 and bool(asset_data.get("storageKey")), asset_data)
    if asset_data.get("url"):
        try:
            with urllib.request.urlopen(client.base + asset_data["url"], timeout=30) as response:
                check("uploaded file is served from /uploads", response.status == 200)
        except urllib.error.URLError as exc:  # pragma: no cover - server-side
            check("uploaded file is served from /uploads", False, exc)
    client.token = admin_token


def workflow_flow(client: Client) -> None:
    print("workflow publish")
    created = client.call(
        "POST", "/api/dashboard/ai-workflow/create",
        {"name": f"e2e 流程 {uuid.uuid4().hex[:4]}", "definition": DEFINITION},
    ).get("data") or {}
    check("workflow create returns draftDefinition", bool(created.get("draftDefinition")), created)
    check("new workflow is unpublished", created.get("publishedVersionId") == 0, created)

    published = client.call(
        "POST", "/api/dashboard/ai-workflow/publish",
        {"workflowId": created.get("id"), "definition": DEFINITION},
    ).get("data") or {}
    check("publish returns AIWorkflowVersion",
          bool(published.get("id")) and published.get("version") == 1, published)

    listed = client.call("GET", "/api/dashboard/ai-workflow/list?page=1&limit=50").get("data") or {}
    row = next((r for r in listed.get("results") or [] if r.get("id") == created.get("id")), {})
    check("workflow list exposes publishedVersionId",
          bool(row) and row.get("publishedVersionId") == published.get("id"),
          row.get("publishedVersionId"))

    versions = client.call(
        "GET", f"/api/dashboard/ai-workflow/version/list?workflowId={created.get('id')}&limit=50"
    ).get("data") or {}
    check("version list is a PageResult", "results" in versions and "page" in versions, versions)
    check("version list has the published version",
          [v.get("version") for v in versions.get("results") or []] == [1], versions.get("results"))

    print("workflow run")
    agent = client.call(
        "POST", "/api/dashboard/ai-agent/create",
        {
            "name": f"e2e 机器人 {uuid.uuid4().hex[:4]}",
            "workflowBindings": [
                {"workflowId": created.get("id"), "workflowVersionId": published.get("id"),
                 "enabled": True}
            ],
        },
    ).get("data") or {}
    check("agent keeps its workflow binding", bool(agent.get("workflowBindings")), agent)

    usage = client.call("GET", f"/api/dashboard/ai-workflow/{created.get('id')}/usage").get("data")
    check("usage lists the bound agent", isinstance(usage, list) and len(usage) >= 1, usage)

    conversation = client.call(
        "POST", "/api/dashboard/conversation/create",
        {"customerName": "e2e 客户", "aiAgentId": agent.get("id"), "status": 1},
    ).get("data") or {}

    client.token, admin_token = "", client.token
    exchanged = client.call(
        "POST", "/api/customer/session_exchange",
        headers={"X-Channel-Id": "web", "X-External-Id": f"e2e-run-{uuid.uuid4().hex[:6]}"},
    ).get("data") or {}
    client.token = exchanged.get("customerSessionToken", "")
    client.call(
        "POST", "/api/message/send",
        {
            "conversationId": conversation.get("id"),
            "content": "e2e 工作流触发",
            "clientMsgId": f"e2e_wf_{uuid.uuid4().hex[:8]}",
        },
    )
    client.token = admin_token

    runs: list[dict] = []
    for _ in range(30):
        page = client.call(
            "GET", f"/api/dashboard/ai-workflow/run/list?aiAgentId={agent.get('id')}&limit=5"
        ).get("data") or {}
        runs = page.get("results") or []
        if runs:
            break
        time.sleep(1)
    check("a run was recorded for the bound agent", bool(runs), page)
    if runs:
        run = runs[0]
        check("run row carries workflowName/statusName",
              bool(run.get("workflowName")) and run.get("statusName") in {"completed", "failed", "interrupted"},
              run)
        check("run row carries durationMs", isinstance(run.get("durationMs"), int), run)
        detail = client.call("GET", f"/api/dashboard/ai-workflow/run/{run['id']}").get("data") or {}
        check("run detail includes the executed definition", bool((detail.get("definition") or {}).get("nodes")),
              list(detail.get("definition") or {}))
        check("run detail includes node traces", bool(detail.get("nodes")),
              [n.get("nodeId") for n in detail.get("nodes") or []])


def ticket_flow(client: Client) -> None:
    print("ticket vocabulary")
    created = client.call(
        "POST", "/api/dashboard/ticket/create",
        {"title": f"e2e 工单 {uuid.uuid4().hex[:4]}", "description": "contract"},
    ).get("data") or {}
    check("ticket create defaults to pending", created.get("status") == "pending", created)
    changed = client.call(
        "POST", "/api/dashboard/ticket/change_status",
        {"id": created.get("id"), "status": "processing"},
    ).get("data") or {}
    check("legacy status aliases normalize to in_progress",
          changed.get("status") == "in_progress", changed)
    filtered = client.call(
        "GET", "/api/dashboard/ticket/list?status=in_progress&limit=50"
    ).get("data") or {}
    check("in_progress filter finds the ticket",
          any(r.get("id") == created.get("id") for r in filtered.get("results") or []),
          [r.get("id") for r in filtered.get("results") or []])
    summary = client.call("GET", "/api/dashboard/ticket/summary").get("data") or {}
    check("summary exposes the counter cards",
          {"all", "pending", "inProgress", "done", "unassigned", "mine", "stale"} <= set(summary), summary)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="KfAgent@2026")
    args = parser.parse_args()

    client = Client(args.base_url)
    if not client.login(args.username, args.password):
        print("login failed", file=sys.stderr)
        return 2

    visitor_flow(client)
    workflow_flow(client)
    ticket_flow(client)

    print()
    if FAILURES:
        print(f"FAILED {len(FAILURES)}: {FAILURES}")
        return 1
    print("all contract checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
