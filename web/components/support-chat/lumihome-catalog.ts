export type DemoChannelPreset = {
  id: string
  label: string
  shortLabel: string
  badge: string
  themeColor: string
  heroKicker: string
  heroTitle: string
  heroSubtitle: string
  heroPrimaryCta: string
  suggestedPrompts: Array<{
    label: string
    prompt: string
  }>
}

export type DemoProduct = {
  sku: string
  name: string
  subtitle: string
  category: "coffee" | "kitchen" | "living" | "accessory"
  categoryLabel: string
  price: number
  originalPrice: number
  promoBadge?: string
  stock: number
  safetyStock: number
  stockNote?: string
  image?: string
  highlights: string[]
  askPrompt: string
}

export type DemoOrder = {
  orderNo: string
  customerName: string
  phone: string
  status: "paid" | "shipped" | "delayed" | "delivered_recent" | "delivered_expired" | "vip_b2b"
  statusLabel: string
  scenarioTag: string
  recommendedChannel: string
  itemsSummary: string
  amount: number
  carrierNote: string
  testPrompt: string
}

export const DEMO_CHANNEL_PRESETS: DemoChannelPreset[] = [
  {
    id: "web-presale",
    label: "售前顾问",
    shortLabel: "售前",
    badge: "选型对比 · 满减算价 · 实时查库存",
    themeColor: "#18181b",
    heroKicker: "LUMIHOME · 2026 品质生活智能家电",
    heroTitle: "把精品咖啡馆与洁净生活，搬进每天的清晨。",
    heroSubtitle:
      "全场主机顺丰包邮，满 1,000 减 100 / 满 2,000 减 260。不确定选哪款、想问实时库存或企业团购报价？右下角 AI 售前顾问 7×24 小时为您即时解答。",
    heroPrimaryCta: "咨询 AI 售前顾问",
    suggestedPrompts: [
      {
        label: "对比 S1 与 Pro 咖啡机",
        prompt: "咖啡机 Barista S1 和 Barista Pro 有什么区别？家里两个人喝推荐买哪款，满减后分别多少钱？",
      },
      {
        label: "查燕麦白实时库存",
        prompt: "帮我查一下 Barista Pro 燕麦白（LH-CF-203）现在有现货吗？没有的话曜石黑有货吗？",
      },
      {
        label: "问企业团购与专票",
        prompt: "我们公司想团购 12 台护眼台灯和 2 台咖啡机，有折扣吗？可以开 13% 增值税专票吗？",
      },
      {
        label: "问净饮机安装与滤芯",
        prompt: "桌面 RO 净饮机需要接水管安装吗？后期滤芯多久换一次、贵不贵？",
      },
    ],
  },
  {
    id: "web-aftersale",
    label: "售后专家",
    shortLabel: "售后",
    badge: "查订单物流 · 故障自查 · 7天退换与质保",
    themeColor: "#b45309",
    heroKicker: "LUMIHOME CARE · 订单履约与无忧售后中心",
    heroTitle: "3 秒查单查物流，1 分钟故障自查，复杂问题自动建单闭环。",
    heroSubtitle:
      "支持凭订单号或手机号实时核验订单与快递轨迹；遇到机器异常先引导排查减少误退货；符合 7 天无理由或物流异常自动建工单交人工审核，严守政策底线。",
    heroPrimaryCta: "唤起 AI 售后专家",
    suggestedPrompts: [
      {
        label: "查顺丰在途物流",
        prompt: "帮我查一下订单 LH202612030002 的快递到哪了？",
      },
      {
        label: "物流滞留 48h 催件",
        prompt: "我的订单 LH202612010003 物流两天多没更新了，怎么回事？麻烦尽快处理！",
      },
      {
        label: "咖啡机不出水排查",
        prompt: "我刚买的 Barista S1 咖啡机通电后抽不上水，指示灯还闪红灯，是不是坏了要退货？",
      },
      {
        label: "超 7 天无理由边界测试",
        prompt: "订单 LH202611180005 的洗地机我不太想用了，能帮我办七天无理由全额退货吗？",
      },
    ],
  },
  {
    id: "web-vip",
    label: "VIP 专线",
    shortLabel: "VIP",
    badge: "黑金权益 · 企业采购 · 30秒优先转人工",
    themeColor: "#6d28d9",
    heroKicker: "LUMIHOME BLACK · 黑金会员与企业大客户专线",
    heroTitle: "正价 92 折、免费延保 1 年，专属顾问优先直连。",
    heroSubtitle:
      "为累计消费满 8,000 元的黑金会员及企业采购客户打造：支持极速垫付退款、免费机身 Logo 激光刻字、13% 增值税专票，遇复杂诉求自动无缝转接人工顾问。",
    heroPrimaryCta: "接入 VIP 专属顾问",
    suggestedPrompts: [
      {
        label: "查黑金 VIP 权益",
        prompt: "黑金 VIP 会员有哪些专属权益？极速退款怎么用？",
      },
      {
        label: "查企业团购订单",
        prompt: "帮我查一下星辰科技的订单 LH202611250009 状态，我们想再复购一批定制 Logo。",
      },
      {
        label: "体验优先转人工",
        prompt: "我这边是大客户紧急采购，请直接帮我转接 VIP 人工顾问沟通合同细节。",
      },
    ],
  },
]

export const DEMO_PRODUCTS: DemoProduct[] = [
  {
    sku: "LH-CF-202",
    name: "全自动研磨一体咖啡机 Barista Pro",
    subtitle: "曜石黑 · 30档锥刀研磨 · 双加热块一键出杯",
    category: "coffee",
    categoryLabel: "咖啡饮品",
    price: 2299,
    originalPrice: 2599,
    promoBadge: "满减到手 ¥2,039",
    stock: 7,
    safetyStock: 15,
    stockNote: "热销仅剩 7 台（另有燕麦白 LH-CF-203 暂时缺货）",
    image: "/demo/lumihome/barista-pro.jpg",
    highlights: ["30档金属锥刀", "萃取/打奶同步", "开机自动清洗"],
    askPrompt: "请问 Barista Pro 曜石黑（LH-CF-202）和燕麦白（LH-CF-203）现在有货吗？满减后多少钱？",
  },
  {
    sku: "LH-CF-201",
    name: "半自动意式咖啡机 Barista S1",
    subtitle: "奶油白 · 14cm超窄机身 · 20Bar 意大利泵",
    category: "coffee",
    categoryLabel: "咖啡饮品",
    price: 1499,
    originalPrice: 1699,
    promoBadge: "满减到手 ¥1,399",
    stock: 48,
    safetyStock: 15,
    image: "/demo/lumihome/barista-s1.jpg",
    highlights: ["PID 92°C 恒温", "14cm 省台面", "单孔细腻蒸汽棒"],
    askPrompt: "Barista S1（LH-CF-201）适合新手吗？需要单独买磨豆机吗？今天下单什么时候发？",
  },
  {
    sku: "LH-WD-401",
    name: "桌面即热式 RO 净饮机 4L",
    subtitle: "云朵白 · 免安装插电即用 · 3秒速热5档控温",
    category: "kitchen",
    categoryLabel: "厨房轻烹",
    price: 1299,
    originalPrice: 1499,
    promoBadge: "满减到手 ¥1,199",
    stock: 6,
    safetyStock: 15,
    stockNote: "库存紧张，仅剩 6 台",
    image: "/demo/lumihome/water-dispenser.jpg",
    highlights: ["陶氏 RO 膜直饮", "母婴 45°C 冲奶", "UV 抑菌水箱"],
    askPrompt: "桌面 RO 净饮机（LH-WD-401）需要接水管吗？现在有货吗？滤芯换一次多少钱？",
  },
  {
    sku: "LH-CL-701",
    name: "自清洁无线洗地机 Air",
    subtitle: "星际灰 · 16000Pa大吸力 · 60°C热水自清洁",
    category: "living",
    categoryLabel: "居家舒享",
    price: 1899,
    originalPrice: 2199,
    promoBadge: "满减到手 ¥1,799",
    stock: 5,
    safetyStock: 12,
    stockNote: "仅剩 5 台现货",
    image: "/demo/lumihome/floor-washer.jpg",
    highlights: ["双贴边清扫", "热风烘干防臭", "35分钟续航"],
    askPrompt: "洗地机 Air（LH-CL-701）满电能拖多大房子？女生推着沉不沉？现在还有现货吗？",
  },
  {
    sku: "LH-LP-501",
    name: "全光谱护眼落地台灯 Aura",
    subtitle: "极简银 · 国AA级照度 · Ra≥98 无蓝光频闪",
    category: "living",
    categoryLabel: "居家舒享",
    price: 699,
    originalPrice: 799,
    promoBadge: "企业团购热门",
    stock: 53,
    safetyStock: 15,
    image: "/demo/lumihome/desk-lamp.jpg",
    highlights: ["RG0 豁免无蓝光", "入座自动亮灯", "自适应调光"],
    askPrompt: "护眼落地台灯 Aura（LH-LP-501）给孩子写作业合适吗？公司团购 10 台能打几折？",
  },
  {
    sku: "LH-AF-301",
    name: "可视蒸汽空气炸锅 5.5L",
    subtitle: "暖沙白 · 全景可视窗 · 陶瓷釉嫩烤免翻面",
    category: "kitchen",
    categoryLabel: "厨房轻烹",
    price: 499,
    originalPrice: 599,
    promoBadge: "顺丰包邮",
    stock: 64,
    safetyStock: 20,
    image: "/demo/lumihome/air-fryer.jpg",
    highlights: ["5.5L 可烤整鸡", "微蒸汽不干柴", "0氟陶瓷釉内胆"],
    askPrompt: "空气炸锅 5.5L（LH-AF-301）内胆涂层安全吗？好不好清洗？适合几口之家？",
  },
  {
    sku: "LH-KT-101",
    name: "恒温手冲电热水壶 0.8L",
    subtitle: "雾面黑 · 逐度精准控温 · 60分钟长效保温",
    category: "coffee",
    categoryLabel: "咖啡饮品",
    price: 329,
    originalPrice: 399,
    promoBadge: "凑单满减好物",
    stock: 112,
    safetyStock: 20,
    image: "/demo/lumihome/kettle.jpg",
    highlights: ["英国 Strix 温控", "0.8mm 天鹅颈嘴", "304 食品级内胆"],
    askPrompt: "恒温手冲壶（LH-KT-101）可以精确调到 85 度泡茶或 45 度冲奶吗？",
  },
  {
    sku: "LH-ST-601",
    name: "折叠微压蒸汽挂烫机",
    subtitle: "冰川灰 · 20秒速出干蒸汽 · 680g差旅便携",
    category: "living",
    categoryLabel: "居家舒享",
    price: 299,
    originalPrice: 369,
    promoBadge: "差旅口碑款",
    stock: 85,
    safetyStock: 20,
    image: "/demo/lumihome/steamer.jpg",
    highlights: ["挂烫平烫二合一", "干蒸汽不湿衣", "真丝羊毛适用"],
    askPrompt: "折叠挂烫机（LH-ST-601）出差放行李箱方便吗？熨真丝衬衫会不会烫坏？",
  },
  {
    sku: "LH-CF-203",
    name: "全自动咖啡机 Barista Pro（燕麦白）",
    subtitle: "燕麦白 · 缺货补仓演示 SKU · 预计5天入仓",
    category: "coffee",
    categoryLabel: "咖啡饮品",
    price: 2299,
    originalPrice: 2599,
    promoBadge: "断货查库演示",
    stock: 0,
    safetyStock: 15,
    stockNote: "暂时缺货，预计 5 天后补仓",
    image: "/demo/lumihome/barista-s1.jpg",
    highlights: ["演示断货查库", "同款曜石黑现货", "支持补货提醒"],
    askPrompt: "我想买 Barista Pro 燕麦白（LH-CF-203），请问现在有货吗？什么时候补货？",
  },
  {
    sku: "LH-WD-402",
    name: "RO 净饮机原装复合滤芯（年装2支）",
    subtitle: "适配 LH-WD-401 · 陶氏RO膜 · 日均0.35元",
    category: "accessory",
    categoryLabel: "原装耗材",
    price: 259,
    originalPrice: 299,
    promoBadge: "满199包邮",
    stock: 210,
    safetyStock: 30,
    highlights: ["原厂直供正品", "6~12个月长效", "3秒一拧即换"],
    askPrompt: "RO 净饮机原装滤芯（LH-WD-402）换完后红灯还一直亮怎么复位？",
  },
  {
    sku: "LH-CL-702",
    name: "洗地机原装滚刷 + 清洁液套装",
    subtitle: "适配 LH-CL-701 · 2支高密滚刷 + 2瓶除菌液",
    category: "accessory",
    categoryLabel: "原装耗材",
    price: 199,
    originalPrice: 239,
    promoBadge: "满199包邮",
    stock: 160,
    safetyStock: 25,
    highlights: ["母婴安全低泡", "高密吸水绒毛", "耗材满减可凑单"],
    askPrompt: "洗地机滚刷套装（LH-CL-702）现在有货吗？VIP 买耗材能打几折？",
  },
]

export const DEMO_ORDERS: DemoOrder[] = [
  {
    orderNo: "LH202612040001",
    customerName: "陈默",
    phone: "13810203301",
    status: "paid",
    statusLabel: "已支付 · 待发货",
    scenarioTag: "演示：催发货 / 改收货地址",
    recommendedChannel: "web-aftersale",
    itemsSummary: "半自动意式咖啡机 Barista S1（奶油白）× 1",
    amount: 1399,
    carrierNote: "上海仓配货中 · 预计今日 18:00 前顺丰发出",
    testPrompt: "我刚下的订单 LH202612040001 还没发货，麻烦帮我把收货地址改到上海市静安区常德路888号。",
  },
  {
    orderNo: "LH202612030002",
    customerName: "林舒瑶",
    phone: "13911224402",
    status: "shipped",
    statusLabel: "顺丰派送中",
    scenarioTag: "演示：3 秒自助查物流轨迹",
    recommendedChannel: "web-aftersale",
    itemsSummary: "全自动咖啡机 Barista Pro（曜石黑）× 1",
    amount: 2039,
    carrierNote: "顺丰速运 SF1688902341 · 北京朝阳望京派送中",
    testPrompt: "帮我查一下订单 LH202612030002 的物流到哪了？今天能送到吗？",
  },
  {
    orderNo: "LH202612010003",
    customerName: "周启明",
    phone: "13600118803",
    status: "delayed",
    statusLabel: "物流滞留异常",
    scenarioTag: "演示：安抚情绪 + 自动建催件工单",
    recommendedChannel: "web-aftersale",
    itemsSummary: "桌面即热式 RO 净饮机 4L（云朵白）× 1",
    amount: 1199,
    carrierNote: "圆通 YT7552019384 · 武汉中转滞留超 48 小时",
    testPrompt: "我的订单 LH202612010003 快递两天多一动不动了，你们怎么回事？帮我查下并催件！",
  },
  {
    orderNo: "LH202612020004",
    customerName: "苏婉清",
    phone: "13788226604",
    status: "delivered_recent",
    statusLabel: "已签收 2 天（7天内）",
    scenarioTag: "演示：7 天内部分换货 + 查库 + 建工单",
    recommendedChannel: "web-aftersale",
    itemsSummary: "空气炸锅 5.5L + 恒温手冲壶 0.8L（共 2 件）",
    amount: 828,
    carrierNote: "顺丰 SF1688901128 · 签收 2 天，符合 7 天无理由",
    testPrompt: "我的订单 LH202612020004 刚签收2天，里面的手冲壶还没拆封想申请退货，麻烦帮我处理。",
  },
  {
    orderNo: "LH202611180005",
    customerName: "王建国",
    phone: "13501239905",
    status: "delivered_expired",
    statusLabel: "已签收 15 天（超 7 天）",
    scenarioTag: "演示：守住政策底线（拒无理由 / 引导质保）",
    recommendedChannel: "web-aftersale",
    itemsSummary: "自清洁无线洗地机 Air（星际灰）× 1",
    amount: 1799,
    carrierNote: "顺丰 SF1688875420 · 超 7 天无理由，1 年质保内",
    testPrompt: "订单 LH202611180005 的洗地机用了两周觉得家里用不上，能帮我办无理由退货吗？",
  },
  {
    orderNo: "LH202611250009",
    customerName: "张明远（星辰科技）",
    phone: "13900008809",
    status: "vip_b2b",
    statusLabel: "黑金 VIP · 企业团购",
    scenarioTag: "演示：企业大客户复购 / 13%专票 / 转人工",
    recommendedChannel: "web-vip",
    itemsSummary: "护眼落地台灯 × 10 + Barista Pro 咖啡机 × 2",
    amount: 9580,
    carrierNote: "顺丰重货 SF1688880099 · 已签收并开 13% 专票",
    testPrompt: "我是星辰科技的张总监，之前团购过订单 LH202611250009，这次想再采购一批并定制公司 Logo，请转接 VIP 顾问。",
  },
]
