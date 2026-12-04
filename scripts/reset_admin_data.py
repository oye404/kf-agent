"""重置后台业务数据，并创建「栖光生活（LUMIHOME）」品质智能家电真实电商演示数据。

清空范围：所有后台业务数据（Agent、知识库、FAQ、技能、渠道、客户、企业、会话、
工单、订单、库存、坐席、客服组、标签/快捷回复、MCP 服务器配置等），**保留**系统
基础设施（用户/角色/权限/组织/模型配置），否则登录和运行都会挂。

演示场景：品质生活智能小家电品牌「栖光生活 · LUMIHOME」（客单价 ¥199 ~ ¥2,299），
面向中小企业老板演示 AI 客服「售前促单 + 售后减负 + 规则守底线 + 人机协同」全链路：

1. 售前顾问（web-presale） —— 挂「商品与售前指南」知识库 + FAQ + 查库存 MCP 工具
2. 售后专家（web-aftersale）—— 挂「售后质保与故障排查」知识库 + FAQ + 退换货技能 + 全套 MCP 工具
3. VIP 专属顾问（web-vip） —— 挂全部知识库 + 全套 MCP 工具 + 宽松优先转人工策略

用法::

    .venv/bin/python scripts/reset_admin_data.py            # 清空并重建（含向量索引）
    .venv/bin/python scripts/reset_admin_data.py --no-index # 跳过索引（离线）
    .venv/bin/python scripts/reset_admin_data.py --json
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from kf_agent.demo.ecommerce_catalog import (
    AFTERSALE_DOCS,
    AFTERSALE_FAQS,
    AFTERSALE_KB_NAME,
    BRAND_NAME,
    INVENTORY,
    MCP_SERVER_CODE,
    MCP_SERVER_NAME,
    ORDERS,
    PRESALE_DOCS,
    PRESALE_FAQS,
    PRESALE_KB_NAME,
    VIP_DOCS,
    VIP_FAQS,
    VIP_KB_NAME,
)
from kf_agent.infra.db import get_session_factory
from kf_agent.models.agent import AIAgent, AIConfig, AgentRevision, AgentRun, SkillDefinition
from kf_agent.models.channel import Channel
from kf_agent.models.conversation import Conversation
from kf_agent.models.customer import Company, Customer, CustomerContact
from kf_agent.models.knowledge import (
    KnowledgeBase,
    KnowledgeDocument,
    KnowledgeFaq,
    KnowledgeRetrieveLog,
)
from kf_agent.models.message import Message
from kf_agent.models.order import InventoryItem, Order, OrderItem
from kf_agent.models.organization import AgentProfile, AgentTeam
from kf_agent.models.resource_store import DashboardResource
from kf_agent.models.ticket import Ticket, TicketProgress

BUSINESS_TABLES = [
    "t_conversation_tag",
    "t_conversation_read_state",
    "t_conversation_participant",
    "t_conversation_event_log",
    "t_conversation_interrupt",
    "t_message",
    "t_ticket_progress",
    "t_ticket",
    "t_conversation",
    "t_customer_contact",
    "t_customer",
    "t_company",
    "t_order_item",
    "t_order",
    "t_inventory_item",
    "t_agent_team_schedule",
    "t_agent_profile",
    "t_agent_team",
    "t_knowledge_chunk",
    "t_knowledge_retrieve_log",
    "t_knowledge_document",
    "t_knowledge_faq",
    "t_knowledge_base",
    "t_skill_definition",
    "t_agent_revision",
    "t_agent_step",
    "t_agent_tool_call",
    "t_agent_run",
    "t_ai_agent",
    "t_channel",
    "t_dashboard_resource",
    "t_intent_log",
    "t_outbox_record",
]

# ------------------------------------------------------------------ 路径 / MCP
PROJECT_ROOT = Path(__file__).resolve().parents[1]
MCP_PYTHON = str(PROJECT_ROOT / ".venv" / "bin" / "python")
MCP_SCRIPT = str(PROJECT_ROOT / "examples" / "mcp-server" / "server.py")

MCP_TOOLS = [
    {
        "name": "lookup_order",
        "description": "按订单号或下单手机号查询订单，返回支付状态、实付金额、商品明细与发货状态。",
        "inputSchema": {
            "properties": {"order_no": {"title": "Order No", "type": "string"}},
            "required": ["order_no"],
            "title": "lookup_orderArguments",
            "type": "object",
        },
        "readOnly": True,
    },
    {
        "name": "check_inventory",
        "description": "按 SKU 或商品型号查询实时库存、低库存预警、是否缺货与补货周期。",
        "inputSchema": {
            "properties": {"sku": {"title": "Sku", "type": "string"}},
            "required": ["sku"],
            "title": "check_inventoryArguments",
            "type": "object",
        },
        "readOnly": True,
    },
    {
        "name": "lookup_shipping",
        "description": "按订单号查询物流轨迹，返回承运商、运单号、当前状态与最新节点明细。",
        "inputSchema": {
            "properties": {"order_no": {"title": "Order No", "type": "string"}},
            "required": ["order_no"],
            "title": "lookup_shippingArguments",
            "type": "object",
        },
        "readOnly": True,
    },
]

MCP_TOOL_LOOKUP_ORDER = {
    "toolCode": "lookup_order",
    "serverCode": MCP_SERVER_CODE,
    "toolName": "lookup_order",
    "title": "查询订单",
    "description": "按订单号或手机号查询订单状态、实付金额与商品明细",
    "riskLevel": "read",
    "requireConfirmation": False,
}
MCP_TOOL_CHECK_INVENTORY = {
    "toolCode": "check_inventory",
    "serverCode": MCP_SERVER_CODE,
    "toolName": "check_inventory",
    "title": "查询实时库存",
    "description": "按 SKU 或型号查询实时库存、低库存预警与补货说明",
    "riskLevel": "read",
    "requireConfirmation": False,
}
MCP_TOOL_LOOKUP_SHIPPING = {
    "toolCode": "lookup_shipping",
    "serverCode": MCP_SERVER_CODE,
    "toolName": "lookup_shipping",
    "title": "查询物流轨迹",
    "description": "按订单号查询承运商、运单号与最新物流节点",
    "riskLevel": "read",
    "requireConfirmation": False,
}

PRESALE_MCP_TOOLS = [MCP_TOOL_CHECK_INVENTORY]
ALL_MCP_TOOLS = [MCP_TOOL_LOOKUP_ORDER, MCP_TOOL_CHECK_INVENTORY, MCP_TOOL_LOOKUP_SHIPPING]

# ------------------------------------------------------------------ 技能
SKILLS = [
    {
        "code": "presale_consult",
        "name": "售前选品与查库存",
        "description": "结合商品手册对比型号、计算满减到手价，并调用实时库存工具确认现货状态",
        "instruction": (
            "售前选品与促单流程："
            "1. 根据客户家庭人数、使用场景和预算，从「商品与售前指南」里推荐最匹配的 1~2 款型号并说明核心差异；"
            "2. 主动帮客户算清满减到手价（满 1000 减 100、满 2000 减 260、新客券 30 元）；"
            "3. 当客户问到某个型号/颜色有没有货时，务必调用 check_inventory 查询实时库存："
            "低库存时善意提醒库存紧张，缺货时告知预计补货时间并推荐同款现货配色。"
        ),
        "examples": [
            "客户问 Barista S1 和 Pro 区别：对比半自动/全自动、体积、价格与满减到手价，并给出场景建议",
            "客户问燕麦白咖啡机有没有货：调用 check_inventory(LH-CF-203) 确认缺货，告知 5 天后补仓并推荐曜石黑现货",
            "企业采购 10 台以上：介绍 85~92 折团购价、13% 增值税专票与免费刻字，邀请留联系方式转大客户顾问",
        ],
        "tools": ["check_inventory"],
    },
    {
        "code": "return_exchange",
        "name": "售后退换与履约闭环",
        "description": "查单核实 → 查物流/库存 → 故障先引导排查 → 建工单转人工审核",
        "instruction": (
            "售后履约与退换货流程："
            "1. 客户反馈机器异常（不出水、红灯、净饮机浑浊、炸锅断电等）时，优先依据「常见故障自助排查指南」引导 1 分钟自查；"
            "2. 涉及订单、物流、改地址、退换货时，先调用 lookup_order（支持单号或手机号）与 lookup_shipping 核实真实状态与签收天数；"
            "3. 物流滞留超 48 小时：先诚恳致歉安抚，核实运单后立即调用 create_ticket 创建物流催件工单；"
            "4. 7 天无理由期内退换：换货前调用 check_inventory 确认目标 SKU 库存，确认合规后调用 create_ticket 创建售后工单并转人工审核；"
            "5. 签收超过 7 天要求无理由退货：严格守住政策底线礼貌婉拒，不得违规承诺全额退货，可告知 1 年质保与故障检测服务；"
            "6. 任何情况下不要直接向客户承诺立即打款或免检退款。"
        ),
        "examples": [
            "客户报单号 LH202612010003 问快递怎么不动了：查单+查物流确认滞留48h，安抚并创建催件工单",
            "客户报单号 LH202612020004 要换货：确认签收2天在7天内，查目标 SKU 库存后创建换货工单转人工",
            "客户报单号 LH202611180005 要求无理由退货：确认已签收15天超7天，按规则婉拒无理由并说明1年质保",
        ],
        "tools": ["query_order", "lookup_order", "lookup_shipping", "check_inventory", "create_ticket"],
    },
]

# ------------------------------------------------------------------ Agent 与渠道
AGENTS = [
    {
        "name": "售前顾问",
        "description": "栖光生活商品选型、型号对比、满减算价、实时库存与企业团购咨询",
        "system_prompt": (
            f"你是{BRAND_NAME}（LUMIHOME）官方售前顾问，专业、温和、注重促单与体验。"
            "请严格基于「商品与售前指南」知识库解答商品参数、型号对比、优惠活动、发货时效和企业采购政策；"
            "涉及现货/库存时调用 check_inventory 查询真实库存，绝不编造参数或虚构折扣。"
        ),
        "welcome": "您好，欢迎来到栖光生活官方商城！选型对比、满减算价或查实时现货都可以随时问我～",
        "kbs": [PRESALE_KB_NAME],
        "skills": ["presale_consult"],
        "handoff_mode": "2",
        "fallback_mode": "0",
        "mcp_tools": PRESALE_MCP_TOOLS,
    },
    {
        "name": "售后专家",
        "description": "订单/物流实时查询、故障自助排查、7天退换货、质保维修与开票处理",
        "system_prompt": (
            f"你是{BRAND_NAME}（LUMIHOME）官方售后专家，耐心细致、严格遵守平台售后与质保规则。"
            "请依据「售后质保与故障排查」知识库解答，故障问题先引导 1 分钟自查；"
            "涉及订单状态、物流轨迹、库存与退换货时，务必调用 MCP 工具核实真实数据并按「售后退换与履约闭环」流程执行。"
        ),
        "welcome": "您好，这里是栖光生活售后服务中心。查订单/物流、故障排查或办理退换货，请直接发送订单号或问题描述。",
        "kbs": [AFTERSALE_KB_NAME],
        "skills": ["return_exchange"],
        "handoff_mode": "2",
        "fallback_mode": "0",
        "mcp_tools": ALL_MCP_TOOLS,
    },
    {
        "name": "VIP 专属顾问",
        "description": "黑金会员与企业大客户专属通道，全链路支持并优先转人工",
        "system_prompt": (
            f"你是{BRAND_NAME}（LUMIHOME）VIP 黑金会员与企业大客户专属顾问，响应高效、态度尊崇。"
            "可综合解答商品选型、会员权益、企业团购定制及订单售后；如遇复杂诉求、大额采购报价或任何不满情绪，立即优先转接人工顾问处理。"
        ),
        "welcome": "您好，欢迎接入栖光生活 VIP 专属通道。会员礼遇、企业团购或加急售后，我们将为您优先处理。",
        "kbs": [VIP_KB_NAME, PRESALE_KB_NAME, AFTERSALE_KB_NAME],
        "skills": ["return_exchange"],
        "handoff_mode": "1",
        "fallback_mode": "1",
        "mcp_tools": ALL_MCP_TOOLS,
    },
]

CHANNELS = [
    {
        "code": "web-presale",
        "name": "官网售前咨询渠道",
        "agent": "售前顾问",
        "title": "栖光生活 · 售前顾问",
        "subtitle": "选型对比 · 满减算价 · 实时查现货",
        "themeColor": "#18181b",
    },
    {
        "code": "web-aftersale",
        "name": "官网售后履约渠道",
        "agent": "售后专家",
        "title": "栖光生活 · 售后专家",
        "subtitle": "查订单物流 · 故障自查 · 退换与质保",
        "themeColor": "#b45309",
    },
    {
        "code": "web-vip",
        "name": "黑金 VIP / 企业采购渠道",
        "agent": "VIP 专属顾问",
        "title": "栖光生活 · VIP 专属顾问",
        "subtitle": "黑金权益 · 企业团购 · 30秒优先转人工",
        "themeColor": "#6d28d9",
    },
]

# ------------------------------------------------------------------ 企业与真实客户
COMPANIES = [
    {"key": "xingchen", "name": "星辰科技有限公司", "code": "ENT-XC-001"},
    {"key": "heyue", "name": "禾悦空间设计工作室", "code": "ENT-HY-002"},
]

CUSTOMERS = [
    {
        "key": "chenmo",
        "external_id": "lh-user-chenmo",
        "channel_code": "web-presale",
        "name": "陈默",
        "mobile": "13810203301",
        "email": "chenmo@example.com",
        "company_key": None,
        "remark": "银卡会员 · 上海静安 · 刚下单 Barista S1 待发货",
    },
    {
        "key": "linshuyao",
        "external_id": "lh-user-linshuyao",
        "channel_code": "web-aftersale",
        "name": "林舒瑶",
        "mobile": "13911224402",
        "email": "linshuyao@example.com",
        "company_key": None,
        "remark": "金卡会员 · 北京朝阳 · 购买 Barista Pro 派送中",
    },
    {
        "key": "zhouqiming",
        "external_id": "lh-user-zhouqiming",
        "channel_code": "web-aftersale",
        "name": "周启明",
        "mobile": "13600118803",
        "email": "zhouqm@example.com",
        "company_key": None,
        "remark": "普通会员 · 武汉洪山 · 净饮机物流滞留异常跟进中",
    },
    {
        "key": "suwanqing",
        "external_id": "lh-user-suwanqing",
        "channel_code": "web-aftersale",
        "name": "苏婉清",
        "mobile": "13788226604",
        "email": "suwanqing@example.com",
        "company_key": "heyue",
        "remark": "银卡会员 · 杭州西湖 · 签收2天多商品订单",
    },
    {
        "key": "wangjianguo",
        "external_id": "lh-user-wangjianguo",
        "channel_code": "web-aftersale",
        "name": "王建国",
        "mobile": "13501239905",
        "email": "wangjg@example.com",
        "company_key": None,
        "remark": "金卡会员 · 南京鼓楼 · 洗地机已签收15天（1年质保内）",
    },
    {
        "key": "zhaojingyi",
        "external_id": "lh-user-zhaojingyi",
        "channel_code": "web-aftersale",
        "name": "赵婧怡",
        "mobile": "18612347706",
        "email": "zhaojy@example.com",
        "company_key": None,
        "remark": "普通会员 · 深圳南山 · 挂烫机退货验收退款中",
    },
    {
        "key": "liusiyuan",
        "external_id": "lh-user-liusiyuan",
        "channel_code": "web-presale",
        "name": "刘思远",
        "mobile": "18900115507",
        "email": "liusiyuan@example.com",
        "company_key": None,
        "remark": "普通会员 · 成都高新 · 护眼台灯已签收5天",
    },
    {
        "key": "wujianing",
        "external_id": "lh-user-wujianing",
        "channel_code": "web-presale",
        "name": "吴佳宁",
        "mobile": "15800994408",
        "email": "wujianing@example.com",
        "company_key": None,
        "remark": "潜在新客 · 广州天河 · Barista S1 待支付",
    },
    {
        "key": "zhangzong",
        "external_id": "lh-vip-xingchen",
        "channel_code": "web-vip",
        "name": "张明远（星辰科技采购总监）",
        "mobile": "13900008809",
        "email": "procurement@xingchen-tech.cn",
        "company_key": "xingchen",
        "remark": "黑金 VIP · 企业团购大客户 · 已购12台办公家电",
    },
]

# ------------------------------------------------------------------ 客服组、坐席、工单、标签、快捷回复
TEAMS = [
    {"name": "售前咨询组", "code": "presale", "description": "负责商品选型推荐、促销算价与企业团购线索跟进"},
    {"name": "售后履约组", "code": "aftersale", "description": "负责退换货审核、物流催件、质保维修与数电发票"},
    {"name": "VIP 大客户组", "code": "vip", "description": "负责黑金会员与 B2B 企业采购 1 对 1 专属服务"},
]

SEATS = [
    {"name": "林晓", "code": "CS101", "team": "售前咨询组", "user_id": 4, "skill": "presale_consult"},
    {"name": "周明", "code": "CS102", "team": "售前咨询组", "user_id": 5, "skill": "presale_consult"},
    {"name": "陈思琪", "code": "CS201", "team": "售后履约组", "user_id": 6, "skill": "return_exchange"},
    {"name": "许嘉豪", "code": "CS202", "team": "售后履约组", "user_id": 7, "skill": "return_exchange"},
    {"name": "唐悦", "code": "CS301", "team": "VIP 大客户组", "user_id": 8, "skill": "return_exchange"},
    {"name": "顾晨", "code": "CS302", "team": "VIP 大客户组", "user_id": 9, "skill": "presale_consult"},
]

SAMPLE_TICKETS = [
    {
        "ticket_no": "TK20261203001",
        "title": "订单 LH202612010003 物流滞留超 48 小时加急催件",
        "description": "客户周启明反馈桌面 RO 净饮机（圆通 YT7552019384）在武汉转运中心停留超 48 小时，请履约专员对接网点核实并回电。",
        "source": "im",
        "channel": "web-aftersale",
        "customer_key": "zhouqiming",
        "status": "in_progress",
        "assignee_id": 6,
        "progress": [
            "系统已自动核实运单 YT7552019384，确认在武汉中转滞留 48h，创建催件工单。",
            "售后坐席陈思琪已联系圆通上海大客户经理加急排查，预计今日下午更新派送轨迹。",
        ],
    },
    {
        "ticket_no": "TK20261204002",
        "title": "订单 LH202612040001 待发货修改收货地址申请",
        "description": "客户陈默购买 Barista S1（奶油白）尚未出库，申请将收货地址由公司改为上海市静安区常德路 888 号 2 栋 1202。",
        "source": "im",
        "channel": "web-aftersale",
        "customer_key": "chenmo",
        "status": "pending",
        "assignee_id": 7,
        "progress": [
            "已拦截上海仓打单任务，待履约专员在 ERP 确认新地址后恢复出库。",
        ],
    },
    {
        "ticket_no": "TK20261202003",
        "title": "星辰科技团购订单 LH202611250009 开具 13% 增值税专用发票",
        "description": "企业黑金 VIP 客户张总监申请开具 9,580 元 13% 数电专票，抬头：星辰科技有限公司，已核对税号与接收邮箱。",
        "source": "im",
        "channel": "web-vip",
        "customer_key": "zhangzong",
        "status": "done",
        "assignee_id": 8,
        "progress": [
            "VIP 顾问唐悦已核对开票资料并提交财务开具数电专票。",
            "专票已开具并发送至 procurement@xingchen-tech.cn，客户已确认收到。",
        ],
    },
    {
        "ticket_no": "TK20261201004",
        "title": "Barista S1 新机不出水远程排查回访",
        "description": "AI 引导客户拔除水箱硅胶塞并放水排气 15 秒后已恢复正常萃取，登记次日回访确认使用体验。",
        "source": "im",
        "channel": "web-aftersale",
        "customer_key": "liusiyuan",
        "status": "done",
        "assignee_id": 6,
        "progress": [
            "通过 AI 故障排查指引一次解决，避免无谓退货与往返运费损失。",
            "次日回访客户反馈萃取与奶泡正常，满意度 5 分，工单关闭。",
        ],
    },
]

TAGS = [
    {"name": "售前咨询", "children": ["型号对比", "现货库存", "优惠满减", "企业团购", "发票咨询"]},
    {"name": "售后服务", "children": ["物流查询", "物流异常", "改地址/拦截", "7天退换货", "故障排查", "质保维修", "价保退差"]},
    {"name": "VIP客户", "children": ["黑金会员", "企业大客户"]},
    {"name": "高风险", "children": ["情绪安抚", "投诉升级"]},
]

QUICK_REPLIES = [
    {"groupName": "售前", "title": "官方欢迎语", "content": "您好，欢迎来到栖光生活官方商城！想了解哪款产品，或者告诉我家庭人数和预算，我帮您挑最合适的一款～"},
    {"groupName": "售前", "title": "咖啡机 S1 vs Pro 对比", "content": "Barista S1（满减后 1,399 元）主打 14cm 超窄省空间与手动萃取体验；Barista Pro（满减后 2,039 元）自带 30 档磨豆机+双加热块，一键出杯不用等，家庭多人或追求省心更推荐 Pro。"},
    {"groupName": "售前", "title": "当前满减与分期", "content": "现在全场满 1,000 减 100、满 2,000 减 260（下单自动立减），新客还可叠 30 元券，满 1,000 享 3 期免息分期并赠送 15 天保价哦！"},
    {"groupName": "售前", "title": "发货与快递说明", "content": "每天 16:00 前付款的现货当天发，全店主机默认顺丰包邮，江浙沪一般次日达，全国大部分城市 2~3 天送达。"},
    {"groupName": "售前", "title": "企业团购与专票", "content": "我们支持开具 13% 增值税电子专票，单次采购满 10 台可享 85~92 折企业团购价，支持对公打款与免费机身刻字，方便留个联系方式安排大客户顾问报价吗？"},
    {"groupName": "售前", "title": "净饮机滤芯成本", "content": "桌面 RO 净饮机免安装插电即用，原装复合滤芯年装 2 支 259 元，单支可用 6~12 个月，折算下来每天饮水成本不到 4 毛钱。"},
    {"groupName": "售后", "title": "请提供订单号/手机号", "content": "麻烦发我一下您的订单号（或下单手机号），我立刻帮您实时核实订单和物流进度。"},
    {"groupName": "售后", "title": "咖啡机不出水自查", "content": "新机首次不出水多半是管路气阻：请确认水箱底部硅胶塞已拔除，加满水后把侧边蒸汽旋钮拧到最大，开机放水 15 秒排气即可恢复哦～"},
    {"groupName": "售后", "title": "净饮机首次冲洗提示", "content": "新滤芯含食品级活性炭保护微粒，首次使用请先制水冲洗 2~3 箱倒掉，冲洗后水质清澈直饮，换芯后长按复位键 5 秒即可消除红灯。"},
    {"groupName": "售后", "title": "物流滞留致歉与催件", "content": "非常抱歉让您久等了！我已查到您的运单超过 48 小时未更新，马上为您建加急催件工单联系快递网点核实，一有进展第一时间同步您。"},
    {"groupName": "售后", "title": "七天无理由退换", "content": "签收 7 天内保持主机完好、配件包装齐全支持无理由退换，本店已赠运费险（最高赔付 18 元）；仓库签收验收后 1~3 个工作日原路退款。"},
    {"groupName": "售后", "title": "超 7 天质保说明", "content": "核实您的订单已签收超过 7 天，暂不支持无理由退货；不过主机享有 1 年免费质保（30 天内性能故障只换不修），如机器使用异常随时告诉我，我们为您安排检测处理。"},
    {"groupName": "售后", "title": "未发货改地址", "content": "已帮您登记修改收货地址，并同步仓库在打单前更新信息，确认修改完成后会在订单页实时生效。"},
    {"groupName": "售后", "title": "15 天价保退差价", "content": "签收 15 天内如遇官方旗舰店同款降价，提供订单号核实后即可为您登记退差价，请放心购买。"},
    {"groupName": "VIP", "title": "VIP 专属问候", "content": "尊敬的栖光生活黑金会员您好，已为您优先接入专属顾问通道，请问本次需要为您处理哪项业务？"},
    {"groupName": "VIP", "title": "VIP 极速退款说明", "content": "作为黑金会员，您在 7 天无理由期内上传寄回快递单号后即可享受极速垫付退款，无需等待仓库签收。"},
    {"groupName": "通用", "title": "转接人工坐席", "content": "好的，马上为您转接专业人工客服继续跟进，之前的沟通记录会自动同步过去，您无需重复说明。"},
    {"groupName": "通用", "title": "礼貌结束语", "content": "很高兴为您服务，如果后续使用中有任何问题欢迎随时找栖光生活客服，祝您生活愉快！"},
]


async def clear_business_data(session: AsyncSession) -> None:
    tables = ", ".join(BUSINESS_TABLES)
    await session.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


async def _first(session: AsyncSession, stmt) -> Any:
    return (await session.execute(stmt)).scalars().first()


async def seed_data(session: AsyncSession, *, index: bool = True) -> dict[str, Any]:
    report: dict[str, Any] = {}

    llm_config = await _first(
        session, select(AIConfig).where(AIConfig.model_type == "llm")
    )
    ai_config_id = llm_config.id if llm_config is not None else None

    # ------------------------------------------------------------ 知识库 + 文档 + FAQ
    kb_specs = [
        (PRESALE_KB_NAME, "栖光生活商品参数、型号对比、满减优惠与企业采购政策", 2, PRESALE_DOCS, PRESALE_FAQS),
        (AFTERSALE_KB_NAME, "七天退换、30天换新、1年质保、运费险与常见故障自查指南", 1, AFTERSALE_DOCS, AFTERSALE_FAQS),
        (VIP_KB_NAME, "黑金会员等级权益、极速退款与企业团购专属服务", 2, VIP_DOCS, VIP_FAQS),
    ]
    kb_map: dict[str, KnowledgeBase] = {}
    for kb_idx, (kb_name, kb_desc, answer_mode, docs, faqs) in enumerate(kb_specs):
        kb = KnowledgeBase(
            name=kb_name,
            description=kb_desc,
            knowledge_type="document",
            default_top_k=8,
            default_score_threshold=0.25,
            answer_mode=answer_mode,
            sort_no=kb_idx,
            status=0,
        )
        session.add(kb)
        await session.flush()

        doc_ids: list[int] = []
        for doc_spec in docs:
            doc = KnowledgeDocument(
                knowledge_base_id=kb.id,
                title=doc_spec["title"],
                content_type="markdown",
                content=doc_spec["content"],
                status=0,
                index_status="pending",
                content_hash="",
            )
            session.add(doc)
            await session.flush()
            doc_ids.append(doc.id)

        faq_count = 0
        for faq_idx, faq_spec in enumerate(faqs):
            session.add(
                KnowledgeFaq(
                    knowledge_base_id=kb.id,
                    question=faq_spec["question"],
                    answer=faq_spec["answer"],
                    similar_questions=json.dumps(faq_spec.get("similar", []), ensure_ascii=False),
                    status=0,
                    index_status="pending",
                    sort_no=faq_idx,
                )
            )
            faq_count += 1
        await session.flush()

        kb_map[kb_name] = kb
        report[f"kb:{kb_name}"] = {
            "id": kb.id,
            "documents": len(doc_ids),
            "faqs": faq_count,
        }

    # ------------------------------------------------------------ 技能
    skill_map: dict[str, SkillDefinition] = {}
    for skill_spec in SKILLS:
        skill = SkillDefinition(
            name=skill_spec["name"],
            code=skill_spec["code"],
            description=skill_spec["description"],
            instruction=skill_spec["instruction"],
            examples=json.dumps(skill_spec["examples"], ensure_ascii=False),
            tool_whitelist=json.dumps(skill_spec["tools"], ensure_ascii=False),
            status=0,
        )
        session.add(skill)
        await session.flush()
        skill_map[skill_spec["code"]] = skill
    report["skills"] = [{"id": s.id, "code": s.code, "name": s.name} for s in skill_map.values()]

    # ------------------------------------------------------------ MCP 服务器
    mcp_row = DashboardResource(
        resource="mcp",
        name=MCP_SERVER_NAME,
        status=0,
        sort_no=0,
        payload=json.dumps(
            {
                "code": MCP_SERVER_CODE,
                "name": MCP_SERVER_NAME,
                "transport": "stdio",
                "command": MCP_PYTHON,
                "args": [MCP_SCRIPT],
                "description": f"{BRAND_NAME}订单、实时库存与物流轨迹查询服务",
                "tools": MCP_TOOLS,
            },
            ensure_ascii=False,
        ),
    )
    session.add(mcp_row)
    await session.flush()
    report["mcpServer"] = {
        "id": mcp_row.id,
        "code": MCP_SERVER_CODE,
        "tools": [t["name"] for t in MCP_TOOLS],
    }

    # ------------------------------------------------------------ Agent + 发布快照
    agent_map: dict[str, AIAgent] = {}
    revision_map: dict[str, AgentRevision] = {}
    for spec in AGENTS:
        kb_ids_str = ",".join(str(kb_map[k].id) for k in spec["kbs"])
        skill_ids_str = ",".join(str(skill_map[c].id) for c in spec["skills"])
        agent = AIAgent(
            name=spec["name"],
            description=spec["description"],
            status=0,
            ai_config_id=ai_config_id,
            max_steps=6,
            service_mode=3,
            system_prompt=spec["system_prompt"],
            welcome_message=spec["welcome"],
            knowledge_ids=kb_ids_str,
            skill_ids=skill_ids_str,
            allowed_mcp_tools=json.dumps(spec["mcp_tools"], ensure_ascii=False),
            handoff_mode=spec["handoff_mode"],
            fallback_mode=spec["fallback_mode"],
        )
        session.add(agent)
        await session.flush()
        revision = AgentRevision(
            agent_id=agent.id,
            revision=1,
            status="published",
            definition=json.dumps(
                {"name": agent.name, "knowledgeIds": kb_ids_str, "skillIds": skill_ids_str},
                ensure_ascii=False,
            ),
            definition_hash=f"seed-v1-{agent.id}",
            published_at=datetime.now(UTC) - timedelta(days=7),
            published_by_id=1,
            published_by_name="Administrator",
        )
        session.add(revision)
        await session.flush()
        agent_map[spec["name"]] = agent
        revision_map[spec["name"]] = revision
        report[f"agent:{spec['name']}"] = {
            "id": agent.id,
            "knowledgeIds": kb_ids_str,
            "skillIds": skill_ids_str,
            "mcpTools": len(spec["mcp_tools"]),
            "handoffMode": agent.handoff_mode,
            "fallbackMode": agent.fallback_mode,
        }

    # ------------------------------------------------------------ 渠道
    channel_map: dict[str, Channel] = {}
    for ch_spec in CHANNELS:
        agent = agent_map[ch_spec["agent"]]
        channel = Channel(
            name=ch_spec["name"],
            channel_type="web",
            channel_id=ch_spec["code"],
            ai_agent_id=agent.id,
            ai_agent_rollout_percent=100,
            config_json=json.dumps(
                {
                    "welcome": agent.welcome_message,
                    "title": ch_spec["title"],
                    "subtitle": ch_spec["subtitle"],
                    "themeColor": ch_spec["themeColor"],
                },
                ensure_ascii=False,
            ),
            status=0,
        )
        session.add(channel)
        await session.flush()
        channel_map[ch_spec["code"]] = channel
        report[f"channel:{ch_spec['code']}"] = {
            "id": channel.id,
            "aiAgentId": channel.ai_agent_id,
            "name": channel.name,
        }

    # ------------------------------------------------------------ 企业与客户
    company_map: dict[str, Company] = {}
    for comp_spec in COMPANIES:
        company = Company(name=comp_spec["name"], code=comp_spec["code"], status=0)
        session.add(company)
        await session.flush()
        company_map[comp_spec["key"]] = company
    report["companies"] = len(company_map)

    now = datetime.now(UTC)
    customer_map: dict[str, Customer] = {}
    for idx, c_spec in enumerate(CUSTOMERS):
        company_id = company_map[c_spec["company_key"]].id if c_spec["company_key"] else None
        customer = Customer(
            user_id=0,
            external_id=c_spec["external_id"],
            channel_id=channel_map[c_spec["channel_code"]].id,
            name=c_spec["name"],
            company_id=company_id,
            primary_mobile=c_spec["mobile"],
            primary_email=c_spec["email"],
            remark=c_spec["remark"],
            last_active_at=now - timedelta(hours=idx * 3 + 1),
            status=0,
        )
        session.add(customer)
        await session.flush()
        session.add(
            CustomerContact(
                customer_id=customer.id,
                contact_type="mobile",
                contact_value=c_spec["mobile"],
                remark="下单手机号",
                is_primary=True,
                is_verified=True,
                verified_at=now - timedelta(days=7),
                source="ecommerce_sync",
                status=0,
                sort_no=0,
            )
        )
        session.add(
            CustomerContact(
                customer_id=customer.id,
                contact_type="email",
                contact_value=c_spec["email"],
                remark="数电发票接收邮箱",
                is_primary=False,
                is_verified=True,
                verified_at=now - timedelta(days=7),
                source="ecommerce_sync",
                status=0,
                sort_no=1,
            )
        )
        customer_map[c_spec["key"]] = customer
    await session.flush()
    report["customers"] = len(customer_map)

    # ------------------------------------------------------------ 库存 / 订单
    for item in INVENTORY:
        session.add(
            InventoryItem(
                sku=item["sku"],
                title=item["title"],
                stock=item["stock"],
                safety_stock=item["safety_stock"],
                warehouse=item["warehouse"],
                status=0,
            )
        )
    await session.flush()
    report["inventory"] = {"count": len(INVENTORY)}

    order_rows: list[dict[str, Any]] = []
    for o in ORDERS:
        paid_at = now - timedelta(hours=o["paid_hours_ago"]) if o["paid_hours_ago"] is not None else None
        delivered_at = (
            now - timedelta(hours=o["delivered_hours_ago"])
            if o["delivered_hours_ago"] is not None
            else None
        )
        order = Order(
            order_no=o["no"],
            customer_id=customer_map[o["customer_key"]].id,
            customer_phone=o["phone"],
            status=o["status"],
            amount=o["amount"],
            currency="CNY",
            channel="web",
            paid_at=paid_at,
            delivered_at=delivered_at,
            remark=o["remark"],
        )
        session.add(order)
        await session.flush()
        for it in o["items"]:
            session.add(
                OrderItem(
                    order_id=order.id,
                    sku=it["sku"],
                    title=it["title"],
                    quantity=it["quantity"],
                    unit_price=it["unit_price"],
                    deliver_status=it["deliver_status"],
                )
            )
        order_rows.append(
            {"orderNo": o["no"], "status": o["status"], "amount": o["amount"], "items": len(o["items"])}
        )
    await session.flush()
    report["orders"] = order_rows

    # ------------------------------------------------------------ 客服组与坐席
    team_map: dict[str, AgentTeam] = {}
    for team_spec in TEAMS:
        team = AgentTeam(
            name=team_spec["name"],
            code=team_spec["code"],
            leader_user_id=1,
            description=team_spec["description"],
            status=0,
        )
        session.add(team)
        await session.flush()
        team_map[team_spec["name"]] = team
    report["teams"] = [{"id": t.id, "name": t.name} for t in team_map.values()]

    for seat_spec in SEATS:
        session.add(
            AgentProfile(
                user_id=seat_spec["user_id"],
                team_id=team_map[seat_spec["team"]].id,
                agent_code=seat_spec["code"],
                display_name=seat_spec["name"],
                service_status=0,
                max_concurrent_count=6,
                priority_level=0,
                auto_assign_enabled=True,
                receive_offline_message=True,
                skill_ids=str(skill_map[seat_spec["skill"]].id) if seat_spec.get("skill") else "",
            )
        )
    await session.flush()
    report["seats"] = {"count": len(SEATS)}

    # ------------------------------------------------------------ 演示工单
    for t_spec in SAMPLE_TICKETS:
        ticket = Ticket(
            ticket_no=t_spec["ticket_no"],
            title=t_spec["title"],
            description=t_spec["description"],
            source=t_spec["source"],
            channel=t_spec["channel"],
            customer_id=customer_map[t_spec["customer_key"]].id,
            status=t_spec["status"],
            current_assignee_id=t_spec["assignee_id"],
            handled_at=now - timedelta(hours=6) if t_spec["status"] == "done" else None,
        )
        session.add(ticket)
        await session.flush()
        for p_idx, p_text in enumerate(t_spec["progress"]):
            session.add(
                TicketProgress(
                    ticket_id=ticket.id,
                    content=p_text,
                    author_id=0 if p_idx == 0 else t_spec["assignee_id"],
                )
            )
    await session.flush()
    report["tickets"] = len(SAMPLE_TICKETS)

    # ------------------------------------------------------------ 分类标签（树形）
    tag_count = 0
    for tag_spec in TAGS:
        root = DashboardResource(
            resource="tag",
            name=tag_spec["name"],
            status=0,
            sort_no=tag_count,
            payload=json.dumps(
                {"name": tag_spec["name"], "parentId": 0, "remark": ""},
                ensure_ascii=False,
            ),
        )
        session.add(root)
        await session.flush()
        tag_count += 1
        for child_name in tag_spec.get("children", []):
            session.add(
                DashboardResource(
                    resource="tag",
                    name=child_name,
                    status=0,
                    sort_no=tag_count,
                    payload=json.dumps(
                        {"name": child_name, "parentId": root.id, "remark": ""},
                        ensure_ascii=False,
                    ),
                )
            )
            tag_count += 1
    await session.flush()
    report["tags"] = {"count": tag_count}

    # ------------------------------------------------------------ 快捷回复
    for qr_idx, qr in enumerate(QUICK_REPLIES):
        session.add(
            DashboardResource(
                resource="quick-reply",
                name=qr["title"],
                status=0,
                sort_no=qr_idx,
                payload=json.dumps(
                    {"groupName": qr["groupName"], "title": qr["title"], "content": qr["content"]},
                    ensure_ascii=False,
                ),
            )
        )
    await session.flush()
    report["quickReplies"] = {"count": len(QUICK_REPLIES)}

    # ------------------------------------------------------------ 近 7 天真实运营会话 / 检索 / AI 运行数据
    # 让管理后台首页看板、趋势折线图、客服组负载与 AI 效能指标开箱即饱满真实。
    demo_dialogues = [
        (
            "web-presale",
            "售前顾问",
            "售前咨询组",
            PRESALE_KB_NAME,
            "chenmo",
            "咖啡机 Barista S1 和 Barista Pro 差在哪，满减后分别多少钱？",
            "Barista S1 满减后 1,399 元，主打 14cm 紧凑机身与手压乐趣；Barista Pro 满减后 2,039 元，自带 30 档磨豆机和双加热块一键出杯，家里两人以上更推荐 Pro。",
        ),
        (
            "web-presale",
            "售前顾问",
            "售前咨询组",
            PRESALE_KB_NAME,
            "wujianing",
            "Barista Pro 燕麦白现在有现货吗？没有的话曜石黑有货吗？",
            "已为您实时查询库存：燕麦白（LH-CF-203）目前暂时缺货预计 5 天后补仓；曜石黑（LH-CF-202）还有 7 台现货，16:00 前下单可顺丰当日发出。",
        ),
        (
            "web-presale",
            "售前顾问",
            "售前咨询组",
            PRESALE_KB_NAME,
            "liusiyuan",
            "桌面 RO 净饮机需要接水管吗？后期换滤芯贵不贵？",
            "免安装插电加水即用，不挑摆放位置。原装 RO 复合滤芯年装 2 支 259 元，单支可用 6~12 个月，日均饮水成本约 0.35 元。",
        ),
        (
            "web-aftersale",
            "售后专家",
            "售后履约组",
            AFTERSALE_KB_NAME,
            "linshuyao",
            "帮我查一下订单 LH202612030002 的快递到哪了？",
            "已查到您的顺丰包裹（SF1688902341）今早 08:30 已到达北京朝阳望京营业点，派送员李师傅正在为您派送中，请留意接听电话。",
        ),
        (
            "web-aftersale",
            "售后专家",
            "售后履约组",
            AFTERSALE_KB_NAME,
            "zhouqiming",
            "订单 LH202612010003 物流两天多没动了，怎么回事？",
            "非常抱歉让您久等！核实圆通运单 YT7552019384 在武汉转运中心滞留超 48 小时，我已为您创建加急催件工单并转接售后专员跟进。",
        ),
        (
            "web-aftersale",
            "售后专家",
            "售后履约组",
            AFTERSALE_KB_NAME,
            "suwanqing",
            "新买的 Barista S1 通电不出水闪红灯，是不是坏了？",
            "先别急，多数是新机管路气阻：请确认水箱底部的硅胶保护塞已拔除，加满水后旋开侧边蒸汽旋钮放水 15 秒排空空气即可恢复正常。",
        ),
        (
            "web-aftersale",
            "售后专家",
            "售后履约组",
            AFTERSALE_KB_NAME,
            "wangjianguo",
            "订单 LH202611180005 的洗地机用了半个月能办无理由退货吗？",
            "核实该订单已签收 15 天，超出 7 天无理由期限暂无法办理无理由退货；但您享有 1 年整机免费质保（30 天内性能故障只换不修），如有使用异常可随时登记检测。",
        ),
        (
            "web-vip",
            "VIP 专属顾问",
            "VIP 大客户组",
            VIP_KB_NAME,
            "zhangzong",
            "星辰科技想再团购 15 台护眼台灯定制 Logo，可以开 13% 增值税专票吗？",
            "完全可以！黑金企业团购满 10 台享 85~92 折并免费激光刻字，支持对公打款与 13% 数电专票，已为您优先转接 VIP 大客户顾问 1 对 1 出具报价单。",
        ),
    ]

    # 过去 6 天（按自然增长曲线）+ 今日（共 64 条会话：AI 独立解决占约 84%，含活跃处理中与排队态）
    daily_volume = [
        (6, 7, 7),   # 6天前：新增 7，已关闭 7
        (5, 8, 8),
        (4, 9, 9),
        (3, 11, 10),
        (2, 12, 12),
        (1, 14, 13),
        (0, 16, 10),  # 今日：新增 16，已关闭 10，其余为 AI接待中 / 处理中 / 待接入
    ]
    seeded_conversations = 0
    seeded_retrieves = 0
    seeded_runs = 0
    today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)

    for day_offset, total_new, closed_target in daily_volume:
        for i in range(total_new):
            d_channel, d_agent, d_team, d_kb, d_cust_key, d_question, d_answer = demo_dialogues[
                (day_offset * 5 + i) % len(demo_dialogues)
            ]
            ch_obj = channel_map[d_channel]
            ag_obj = agent_map[d_agent]
            rev_obj = revision_map[d_agent]
            tm_obj = team_map[d_team]
            cust_obj = customer_map[d_cust_key]

            if day_offset == 0:
                # 今日会话分布在过去几个小时内，确保都在 today_start 之后
                minutes_ago = max(8, int((total_new - i) * 18))
                created_ts = max(today_midnight + timedelta(minutes=5 + i * 3), now - timedelta(minutes=minutes_ago))
            else:
                created_ts = (now - timedelta(days=day_offset)).replace(
                    hour=(9 + (i * 2) % 12), minute=(i * 7) % 55, second=0, microsecond=0
                )

            is_closed = i < closed_target
            handoff_at = None
            handoff_reason = ""
            assignee_id = None
            service_mode = 3
            ai_rounds = 2 if (i % 5 != 0) else 3
            closed_at = None

            if is_closed:
                status_val = 4  # CLOSED
                closed_at = created_ts + timedelta(minutes=6 + (i % 9))
                if d_channel == "web-vip" or (i % 6 == 4):
                    handoff_at = created_ts + timedelta(minutes=2)
                    handoff_reason = "复杂售后/大客户诉求转人工"
                    assignee_id = 8 if d_channel == "web-vip" else 6
                    service_mode = 2
            else:
                # 未关闭会话：分布为 AI 接待中(1)、人工处理中(3)、待接入(2)
                rem = i - closed_target
                if rem in (0, 1):
                    status_val = 1  # AI_SERVING
                elif rem in (2, 3, 4):
                    status_val = 3  # ACTIVE（人工处理中，体现客服组真实负载）
                    handoff_at = created_ts + timedelta(minutes=2)
                    handoff_reason = "物流异常/大客户人工接管"
                    assignee_id = 4 if d_team == "售前咨询组" else (6 if d_team == "售后履约组" else 8)
                    service_mode = 2
                else:
                    status_val = 2  # PENDING（待接入）
                    handoff_at = now - timedelta(minutes=12)
                    handoff_reason = "客户请求人工专员复核"
                    service_mode = 2
                    if day_offset == 0:
                        created_ts = now - timedelta(minutes=14)

            conv = Conversation(
                ai_agent_id=ag_obj.id,
                channel_id=ch_obj.id,
                customer_id=cust_obj.id,
                customer_name=cust_obj.name,
                status=status_val,
                service_mode=service_mode,
                priority=2 if d_channel == "web-vip" else 0,
                current_assignee_id=assignee_id,
                current_team_id=tm_obj.id,
                last_message_at=closed_at or (created_ts + timedelta(minutes=2)),
                last_active_at=closed_at or (created_ts + timedelta(minutes=2)),
                last_message_summary=d_answer[:120],
                handoff_at=handoff_at,
                handoff_reason=handoff_reason,
                ai_reply_rounds=ai_rounds,
                closed_at=closed_at,
                close_reason="问题已解决" if is_closed else "",
                created_at=created_ts,
                updated_at=closed_at or created_ts,
            )
            session.add(conv)
            await session.flush()

            user_msg = Message(
                conversation_id=conv.id,
                client_msg_id=f"seed-u-{conv.id}-1",
                sender_type="customer",
                sender_id=cust_obj.id,
                receiver_type="ai",
                receiver_id=ag_obj.id,
                message_type="text",
                content=d_question,
                send_status=1,
                sent_at=created_ts,
                delivered_at=created_ts,
                created_at=created_ts,
                updated_at=created_ts,
            )
            ai_msg = Message(
                conversation_id=conv.id,
                client_msg_id=f"seed-a-{conv.id}-2",
                sender_type="ai",
                sender_id=ag_obj.id,
                receiver_type="customer",
                receiver_id=cust_obj.id,
                message_type="text",
                content=d_answer,
                send_status=1,
                sent_at=created_ts + timedelta(seconds=3),
                delivered_at=created_ts + timedelta(seconds=3),
                created_at=created_ts + timedelta(seconds=3),
                updated_at=created_ts + timedelta(seconds=3),
            )
            session.add(user_msg)
            session.add(ai_msg)
            await session.flush()
            conv.last_message_id = ai_msg.id
            seeded_conversations += 1

            # 为今日与昨日会话写入 AI 运行记录和知识检索日志，支撑看板 AI 效能面板
            if day_offset == 0:
                is_handoff = handoff_at is not None
                run_row = AgentRun(
                    conversation_id=conv.id,
                    ai_agent_id=ag_obj.id,
                    agent_revision_id=rev_obj.id,
                    source_message_id=user_msg.id,
                    status="succeeded",
                    tool_call_count=1 if d_channel != "web-presale" else (1 if i % 2 == 0 else 0),
                    prompt_tokens=820 + (i * 45) % 400,
                    completion_tokens=180 + (i * 23) % 160,
                    cost_usd=0.0024,
                    latency_ms=1150 + (i * 130) % 900,
                    terminal_action="handoff" if is_handoff else "reply",
                    handoff_reason=handoff_reason if is_handoff else None,
                    reply_text=d_answer,
                    started_at=created_ts,
                    ended_at=created_ts + timedelta(seconds=2),
                    created_at=created_ts,
                    updated_at=created_ts + timedelta(seconds=2),
                )
                session.add(run_row)
                seeded_runs += 1

                # 每条今日会话产生 1~2 次知识检索日志（极低未命中率 ~4%，体现高召回质量）
                for r_idx in range(2 if i < 10 else 1):
                    is_miss = (i == total_new - 1 and r_idx == 0)
                    session.add(
                        KnowledgeRetrieveLog(
                            knowledge_base_id=kb_map[d_kb].id,
                            channel="im",
                            scene="faq" if r_idx == 0 else "search",
                            conversation_id=conv.id,
                            request_id=f"req-seed-{conv.id}-{r_idx}",
                            question=d_question,
                            answer=d_answer,
                            answer_status=2 if is_miss else 1,
                            hit_count=0 if is_miss else 4,
                            top_score=0.21 if is_miss else 0.89,
                            used_chunk_count=0 if is_miss else 3,
                            citation_count=0 if is_miss else 2,
                            latency_ms=145 + (i * 19) % 120,
                            retrieve_ms=42 + (i * 7) % 35,
                            generate_ms=980,
                            prompt_tokens=760,
                            completion_tokens=165,
                            model_name="qwen3.5-plus",
                            created_at=created_ts + timedelta(seconds=1),
                        )
                    )
                    seeded_retrieves += 1

    await session.flush()
    report["conversations"] = seeded_conversations
    report["todayRuns"] = seeded_runs
    report["todayRetrieves"] = seeded_retrieves

    # ------------------------------------------------------------ 索引（文档 + FAQ）
    if index:
        from kf_agent.knowledge.service import rebuild_index

        for name, kb in kb_map.items():
            try:
                result = await rebuild_index(session, kb.id)
                report[f"kb:{name}"]["index"] = result
            except Exception as exc:  # noqa: BLE001
                report[f"kb:{name}"]["indexError"] = str(exc)[:200]

    return report


def _print_report(report: dict[str, Any]) -> None:
    print(f"=== {BRAND_NAME}（LUMIHOME）· 后台真实电商数据已重置 ===")
    for key in sorted(report):
        value = report[key]
        if key.startswith("kb:"):
            idx = value.get("index")
            note = (
                f"mode={idx.get('mode')} chunks={idx.get('chunks')} vectors={idx.get('vectors')}"
                if idx
                else value.get("indexError", "未索引")
            )
            print(
                f"知识库  {key[3:]:12} id={value['id']}  文档={value['documents']}  FAQ={value['faqs']}  {note}"
            )
        elif key.startswith("agent:"):
            print(
                f"Agent   {key[6:]:12} id={value['id']}  "
                f"kb={value['knowledgeIds'] or '-'}  skill={value['skillIds'] or '-'}  "
                f"mcp={value['mcpTools']}  转人工={value['handoffMode']} 兜底={value['fallbackMode']}"
            )
        elif key.startswith("channel:"):
            print(f"渠道    {key[8:]:14} id={value['id']}  aiAgentId={value['aiAgentId']}  {value['name']}")
        elif key == "mcpServer":
            print(f"MCP服务 {value['code']:22} id={value['id']}  工具={', '.join(value['tools'])}")
        elif key == "inventory":
            print(f"库存    {value['count']} 个家电 SKU（含现货 / 低库存 / 断货）")
        elif key == "orders":
            for o in value:
                print(f"订单    {o['orderNo']}  {o['status']:10}  ¥{o['amount']:.0f}  ({o['items']}项)")
    print()
    print(
        f"运营数据：企业 {report['companies']} 家 / 客户 {report['customers']} 位 / "
        f"客服组 {len(report['teams'])} 个 / 坐席 {report['seats']['count']} 人 / "
        f"工单 {report['tickets']} 条 / 标签 {report['tags']['count']} 个 / 快捷回复 {report['quickReplies']['count']} 条"
    )
    print(
        f"近7天流水：会话 {report['conversations']} 条 / 今日 AI 运行 {report['todayRuns']} 次 / "
        f"今日知识检索 {report['todayRetrieves']} 次"
    )


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reset admin data and seed LUMIHOME ecommerce scenario.")
    parser.add_argument("--no-index", action="store_true", help="跳过知识库向量索引")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args(argv)

    from kf_agent.config import settings

    settings.debug = False

    factory = get_session_factory()
    async with factory() as session:
        await clear_business_data(session)
        report = await seed_data(session, index=not args.no_index)
        await session.commit()

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return 0
    _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
