# 示例 MCP Server（云裳服饰订单物流服务）

一个演示用的最小 MCP server，模拟"外部电商订单/物流系统"，用于联调验证 kf-agent 的 MCP 工具链路。

## 暴露的工具

| 工具 | 参数 | 说明 |
|---|---|---|
| `lookup_order` | `order_no: str` | 按订单号查订单，返回支付状态、金额、发货状态、商品名 |
| `check_inventory` | `sku: str` | 按 SKU 查库存，返回库存数、是否低于安全库存 |
| `lookup_shipping` | `order_no: str` | 按订单号查物流，返回承运商、运单号、物流状态与轨迹节点 |

内置模拟数据（与后台 `reset_admin_data.py` 的云裳服饰数据呼应）：

- 订单：`YS202611200001`（已支付待发货）、`YS202611200002`（已发货在途）、
  `YS202611200003`（已完成已签收）、`YS202611200004`（已支付待发货）
- 库存：`YS-TS-001` T恤、`YS-SH-002` 衬衫、`YS-DR-003` 连衣裙、`YS-JK-004` 防晒夹克、
  `YS-PN-005` 牛仔裤、`YS-KT-006` 针织开衫。其中衬衫（8<20）、防晒夹克（6<20）为低库存。
- 物流：在途订单有顺丰运单与三段轨迹，待发货订单无运单号，已完成订单有中通签收轨迹。

## 本地运行

```bash
.venv/bin/python examples/mcp-server/server.py
```

它以 stdio 协议运行，等待 MCP 客户端连接，不会自己打印东西。

## 在 kf-agent 后台接入

1. 进入后台「AI 能力 → MCP」，新建一个服务器，填：

   | 字段 | 值 |
   |---|---|
   | 名称 | 云裳订单服务 |
   | 传输方式 | stdio |
   | 启动命令 | `<项目目录>/.venv/bin/python` |
   | 参数 | `<项目目录>/examples/mcp-server/server.py` |

   > ⚠️ 启动命令必须用**项目虚拟环境的 Python 绝对路径**（`.venv/bin/python`），
   > 不能填裸 `python`——裸 `python` 指向系统 Python，没有装 `mcp` 包，
   > server 会因 `No module named 'mcp'` 启动失败。

2. 保存后在列表里点「测试连接」，应能看到 3 个工具。
3. 在「AI Agent」编辑器里勾选 `lookup_order` / `check_inventory` / `lookup_shipping`，保存。
4. AI 客服运行时即可调用这三个外部工具。执行 `reset_admin_data.py` 会自动完成上述配置。

## 说明

`lookup_order` / `check_inventory` 与内置的 `query_order` / `query_inventory` 功能重叠，
`lookup_shipping` 则是电商场景专用（内置工具无物流能力）。三者用于验证
「外部 MCP 工具」和「内置工具」走同一条分发链路（策略、确认、幂等、脱敏、审计）。
