"""敏感信息（PII）脱敏工具（对应 SPEC 10 第 7 节）。

三个使用场景：写日志、审计预览、工具结果回喂模型。

**设计定位是"尽力而为"**：只兜住常见的结构化标识（手机号、邮箱、身份证、银行卡），
不承诺能识别任意自由文本里的隐私。真正的数据安全仍要靠最小化采集与访问控制，
不能指望正则。

各正则都带 ``(?<!\\d)`` / ``(?!\\d)`` 边界断言：没有它的话，
一个 18 位订单号会被切成"前 11 位当成手机号"这种错误脱敏，
结果是既泄露了真实号码，又把无关数字改坏。
"""

from __future__ import annotations

import re

PII_PATTERNS: dict[str, tuple[str, str]] = {
    "phone": (r"(?<!\d)1[3-9]\d{9}(?!\d)", "[PHONE]"),
    "email": (r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", "[EMAIL]"),
    "id_card": (r"(?<!\d)\d{17}[\dXx](?!\d)", "[IDCARD]"),
    "bank_card": (r"(?<!\d)\d{16,19}(?!\d)", "[CARD]"),
}


def redact_pii(text: str) -> str:
    """把常见敏感标识替换成占位符。

    替换顺序有影响：银行卡规则（16~19 位连续数字）会匹配身份证（18 位），
    所以身份证规则必须排在其前面，先替换掉才能避免被误判成银行卡。
    当前字典的插入顺序已满足这个约束，调整顺序时需留意。
    """
    if not text:
        return text
    for pattern, replacement in PII_PATTERNS.values():
        text = re.sub(pattern, replacement, text)
    return text


def mask_phone(phone: str) -> str:
    """手机号展示脱敏：保留前 3 位与后 4 位。

    位数不足 7 位时原样返回——短号码不构成完整手机号，硬套掩码反而让人误解。
    """
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) < 7:
        return phone or ""
    return f"{digits[:3]}****{digits[-4:]}"


def mask_email(email: str) -> str:
    """邮箱展示脱敏：只保留用户名首字符（``a***@example.com``）。"""
    if "@" not in (email or ""):
        return email or ""
    local, domain = email.split("@", 1)
    keep = local[:1] if local else ""
    return f"{keep}***@{domain}"


def pii_processor(logger, method_name, event_dict):  # pragma: no cover - structlog 钩子
    """structlog 处理器：写日志前对每个字符串字段统一脱敏。

    接在日志管道里做一次，比在每个 log 调用点手动脱敏更可靠——
    手动的做法总会漏掉某处。
    """
    for key, value in list(event_dict.items()):
        if isinstance(value, str):
            event_dict[key] = redact_pii(value)
    return event_dict
