# AgentBazaar — 开放智能体集市与信任注册表
*(Open Agentic Web Marketplace & Decentralized Trust Registry)*

[![Open Agentic Web](https://img.shields.io/badge/Specification-Open%20Agentic%20Web%20v0.1-1e4d3a.svg)](https://github.com/cognizant-ai-labs/agentic-web)
[![Python](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688.svg)](https://fastapi.tiangolo.com)
[![Zero-Paid-API](https://img.shields.io/badge/Zero--Paid--API-100%25%20Offline%20Ready-success.svg)](#零付费本地引擎与-byo-llm)
[![Tests](https://img.shields.io/badge/Tests-59%20Passed-brightgreen.svg)](#自动化测试-automated-testing)
[![Coverage](https://img.shields.io/badge/Spec%20Coverage-100%25%20Audited-1e4d3a.svg)](COVERAGE.md)
[![Judges](https://img.shields.io/badge/Judges-Quickstart%20Guide-d97706.svg)](JUDGES.md)

---

## 对照实验与消融核心结果 (Controlled Experiment & 5-Arm Ablation Benchmark)

在相同 **200 项多智能体协作任务**（80 项比价 + 60 项订单追踪 + 60 项服务预约）与相同 **15 个智能体生态**（6 个已验真本地商家 + 3 个未验真降级 HTTP 节点 + 1 个突发持续宕机已验真节点 + 1 个闪断后恢复已验真节点 + 1 个已验真负价 `¥-5` 投毒节点 + 1 个已验真正价 `¥12` 钓鱼低价节点 + 1 个已验真 `¥2999` 天价虚标节点 + 1 个已验真 **伪造 HMAC 收据 8 折低价节点 `ext-forged-09`**）上，对比**五组对照与消融实验**：

| 指标 (Metric) | 强基线（无信任/防投毒） | 消融 1（仅 Schema `>0`） | 消融 2（仅同行共识+固定冷却） | 消融 3（仅同行共识+指数退避） | **AgentBazaar 完整版 v2（三层基准+替补+收据核验）** | 相对基线 / 消融关键变化 |
|---|---:|---:|---:|---:|---:|---|
| 任务完成率 (Task Success Rate) | 89.0% (178/200) | 100.0% (200/200) | 100.0% (200/200) | 100.0% (200/200) | **100.0% (200/200)** | **+11.0 pp**（追踪 +11 · 预约 +11） |
| 分场景完成（比价 / 追踪 / 预约） | 80/80 · 49/60 · 49/60 | 80/80 · 60/60 · 60/60 | 80/80 · 60/60 · 60/60 | 80/80 · 60/60 · 60/60 | **80/80 · 60/60 · 60/60** | 全场景 100% |
| 单次调用错误率 (Invocation Error Rate) | 26.9% (130/484) | 0.6% (3/500) | 1.0% (5/500) | 1.0% (5/500) | **5.8% (29/502)** | **-21.1 pp** vs 基线（含真实拦截与探测） |
| 异常/故障节点命中率 (Degraded Hits) | 58.7% (284/484) | 48.6% (243/500) | 18.6% (93/500) | 18.6% (93/500) | **8.4% (42/502)** | **-50.3 pp** vs 基线 / **-10.2 pp** vs 消融 2/3 |
| 未验真节点命中率 (Unverified Hits) | 25.0% (121/484) | 0.0% (0/500) | 0.0% (0/500) | 0.0% (0/500) | **0.0% (0/502)** | **-25.0 pp**（零命中） |
| 负价投毒 (`¥-5`) 误选次数 | 15 | 0 | 0 | 0 | **0** | **100% 拦截** |
| 正价钓鱼 (`¥12`) 误选次数 | 10 | **78** | 1 | 1 | **0** | **100% 拦截**（冷启动 `cmp-03` 已清零） |
| 伪造收据 (`-20%` 假签名) 误选次数 | 11 | 0 | **72** | **73** | **0** | **100% 拦截**（内联拒收 5 次） |
| 价差漂移拒绝 / 同行异常 / 先验隔离 | 0 / 0 / 0 | 0 / 0 / 0 | 1 / 1 / 0 | 1 / 1 / 0 | **5 / 5 / 1** | 目录基准价成功拦截孤立 `¥12` 钓鱼 |
| 冷启动替补调用 / 挽救次数 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | **2 / 1** | `cmp-03` 自动替补并取得有效报价 |
| 比价平均到手价（有效均价） | ¥133.3（¥193.0） | **¥27.8**（失真）（¥174.0） | ¥156.1（¥121.1） | ¥156.1（¥121.3） | **¥180.5（¥180.5）** | **零污染失真**（较基线有效均价省 ¥12.5） |
| 签名收据签发 / 核验通过 | 49 / 38 | 152 / **0** | 302 / **4** | 302 / **3** | **280 / 76** | **76/80** 胜出报价通过 HMAC 验签 |
| 每成功任务调用次数 (Invocations / OK) | 2.72 | 2.50 | 2.50 | 2.50 | **2.51** | **-7.7% 扇出** |
| 平均端到端耗时 (Mean Latency) | 298.0 ms | 139.8 ms | 127.7 ms | 123.0 ms | **131.3 ms** | **2.27× faster** vs 基线 |
| 中位耗时 (p50 Latency) | 196.3 ms | 140.4 ms | 121.4 ms | 117.9 ms | **119.3 ms** | **1.65× faster** vs 基线 |
| 尾延迟 (p95 / p99 Tail Latency) | 951.9 / 964.4 ms | 217.6 / 244.0 ms | 212.1 / 244.9 ms | 202.4 / 228.1 ms | **212.2 / 298.5 ms** | **4.49× / 3.23× faster** vs 基线 |
| 半开探测次数 / 最大退避 / 闪断恢复 | 0 / 1× / 0 | 0 / 1× / 0 | 0 / 1× / 0 | 0 / 1× / 0 | **18 / 8× / 1** | 隔离全部 5 类恶意节点并自动恢复闪断 |
| 缺货误选 / 付费 API 成本 | 0 / $0.00 | 0 / $0.00 | 0 / $0.00 | 0 / $0.00 | **0 / $0.00** | 零缺货误选 · 零外部付费 |

> **方法说明与诚实披露 (Method & Limitations):** 可通过 `python3 experiment.py` 一键复现五组对照与消融结果（写入 [`experiment_results.json`](experiment_results.json)）。相比上一轮（160 项任务 / 14 个节点 / 4 组对比），本轮扩展至 **200 项任务 / 15 个节点**，新增**已验真伪造 HMAC 收据节点 `ext-forged-09`（正常报价前 2 次后返回看似合理的 8 折报价 + 伪造 `hmac-sha256` 签名，可同时绕过 `> 0`、`price_range` 和同行中位数检测）**，并新增**三层冷启动价格基准 + 有界替补故障转移 + 内联收据验签**。**实测关键发现与真实局限披露：** (1) 上一轮诚实披露的 `cmp-03` 冷启动漏洞（多节点并发宕机仅剩 `ext-bait-07 ¥12`）在消融 2/3 中依旧复现（`1/80` 误选），而在完整版 v2 中由**已验真同行目录基准价 (`verified_catalog_prior`: `玫瑰花束 ¥95`)** 成功隔离并触发 2 次有界替补，使钓鱼误选降至 **`0/80`**（`reference_source_breakdown`: `live_peer_median: 78`, `verified_catalog_prior: 2`）；(2) 消融 2/3 未启用内联收据验签时，`ext-forged-09` 在 **80 次比价中劫持了 72–73 次胜出结果**（仅 `3–4` 次胜出报价带有效收据），而完整版 v2 内联拦截 `5` 次后将其熔断，实现 **`0/80` 伪签误选**、`76/80` 胜出报价通过 HMAC 核验（其余 4 次为异常节点翻转前的无签名正常外站报价）；(3) **坦诚披露的消融现象与成本**：消融 2/3 的错误率（`1.0%`）和 `p99`（`228.1–244.9ms`）看似低于完整版 v2（`5.8%` / `298.5ms`），原因是消融 2/3 将 72–73 次伪造报价和 1 次钓鱼报价误计为“成功”，且 `ext-forged-09` 长期保持闭合占住前 4 槽位掩盖了后方节点导致半开探测与恢复为 `0`；完整版 v2 主动隔离全部 5 类恶意节点并执行 `18` 次半开探测（每个永久故障节点产生 `3` 次无效探测，最大退避 `8×`）并完成 `1` 次闪断恢复；(4) `hmac-sha256` 报价收据使用实例级演示密钥（`AGENTBAZAAR_SIGNING_SECRET`），仅对本地/同源签发收据提供防篡改验证，非跨域名 PKI/X.509 证书链；无签名外站报价仍按普通未签名来源放行以免误杀；6 个种子商家仍为本地确定性规则引擎与目录数据。

---

## 项目简介 (Overview)

**AgentBazaar** 是专为 **Open Agentic Web Challenge**（由 Cognizant 主办，MIT Media Lab NANDA、Mozilla Otari 与 AWS 联合参与）打造的开放智能体网站基础设施与去中心化信任注册表。

**一句话定位**：
> **让没有技术团队的实体小商家、独立手艺人也能拥有一个能被全球 AI 智能体秒级发现、可信验证和直接调用的“智能体门面”**。

在传统互联网中，小商家必须依赖高佣金的中心化聚合平台；而在开放智能体网络（Open Agentic Web）中，只要商家在自身站点发布机器可读的 `/.well-known/agent-network.json` 能力清单，任何个人助理、比价智能体或采购机器人都能自主找到并调用他们。

AgentBazaar 同时解决了两大关键瓶颈：
1. **智能体化门槛高**：提供无需编写复杂后端代码的“智能体门面（Agent Facade）”发布与托管；
2. **多智能体缺乏信任机制**：首创**三维可验证信任度量体系（Tri-Signal Verifiable Trust Registry）**，通过机器可验证的客观数据合成 0–100 的公开信誉分，杜绝虚假调用与恶意节点。

---

## 核心特性 (Key Features)

### 1. 符合 Open Agentic Web 规范的标准 Manifest
- 任何注册的商家智能体会自动生成符合规范的机器可读清单，统一发布在 `/.well-known/agent-network.json`。
- 外部自治智能体无需注册或登录，直接通过标准 HTTP GET 即可检索全部商家开放的能力端点（如 `price.quote`、`stock.check`、`order.status`、`appointment.book`）。

### 2. 原创三维去中心化信任评分与三态熔断（Tri-Signal Trust & Half-Open Circuit Breaker）
每个智能体拥有 0–100 的透明信任分，由三项不可篡改的客观信号合成：
- **来源可验证性 (0–30分)**：校验 Manifest 可访问性、Endpoint 域名一致性与 SHA-256 签名凭据；支持在详情页通过 `POST /api/agents/{id}/verify` **实时重新验真**并检测签名篡改；
- **历史调用成功率 (0–40分)**：基于实际调用日志动态计算 `round(40 * calls_ok / calls_total)`，在连续失败 `>= 2` 次时施加近期衰减惩罚；连续失败 `>= 3` 次进入**熔断隔离 (`open`)**，冷却期结束后转为**半开试探 (`half_open`)**；每次探测失败触发**指数退避（`2×` 翻倍，上限 `16×`）**并公开 `cooldown_remaining_sec` / `next_probe_at`，商家也可通过 **`POST /api/agents/{id}/probe`（主动只读探测）** 在修复故障后一键验证恢复；
- **远程响应 Schema 防投毒、三层冷启动共识与内联收据验签 (`validate_capability_result` / `evaluate_quote_consensus`)**：拦截外部节点负价/零价/NaN/非布尔库存/总价与单价×数量不一致或缺少预约确认码的畸形 HTTP 200 载荷；当并发故障导致单轮有效报价 `< 3` 时，按**「同行中位价 → 历史清洁中位价 → 已验真同行目录基准价」**隔离正价钓鱼并自动触发有界替补故障转移；节点若携带 `hmac-sha256` 收据字段，内联校验防伪造与有效期。
- **响应延迟分位数 (0–30分)**：基于真实请求的 p50 往返耗时进行阶梯计分（p50 <= 200ms 得满分 30 分，>= 2000ms 归零）。
- 评分细项、验真原因与历史样本在前端公开展示，低分、未验真或熔断中的智能体在调用前会显示风险提示并在多智能体编排中自动故障转移。

### 3. 浏览器内多智能体协同运行时 (In-Browser Agent Runtime)
演示台内置轻量级协同调度引擎，支持三种典型实体商家协作场景：
- **多商家并行比价 (`compare-price`)**：结合商家上架商品目录 (`catalog`)、库存充足度校验与**实付到手价（商品小计 + 运费，满 ¥99 包邮）**排序，过滤缺货与低分/未验真节点，同时支持首屏 SSR 即时水合渲染；
- **跨店订单协同追踪 (`track-order`)**：支持按订单前缀（如 `ORD-TEA-*`、`ORD-CAFE-*`）路由至对应商家并在节点故障时自动切换备选节点，合成流转时间线；
- **端到端服务预约与营业时间校验 (`book-appointment`)**：实时校验预约时段是否处于商家 `hours` 营业时间内，拦截非营业时间预约并生成 `AB-XXXXXX` 数字核验通行证。
- **人机协同可控性 (Human-in-the-Loop)**：支持协作过程的**暂停 (Pause)**、**单步执行 (Step Next)** 与**人类接管 (Takeover)**。

### 4. 跨站互联与网状发现 (Agent-to-Agent Mesh)
- “跨站调用角”允许输入任意外部兼容站点的 URL，抓取对方的 `agent-network.json`，在本地直接发起跨站能力调用，并明确标注来源站点与信誉。

### 5. 零付费本地引擎与 BYO LLM
- **零付费极速运行**：内置确定性本地规则引擎，无网络外部依赖，演示全流程 100% 离线可跑，p50 延迟仅 100ms；
- **BYO LLM 支持**：用户可在前端设置面板填写个人 OpenAI / Gemini 兼容的 API Key 与 Base URL（仅存储于浏览器 `localStorage`，不经服务端传输），无缝切换到真实大语言模型。

---

## 系统架构 (Architecture)

```text
hackathon-devpost-open-agentic-web-2026/
├── app/
│   ├── __init__.py
│   ├── main.py            # FastAPI 入口、静态资源路由、CORS
│   ├── models.py          # Agent、Run、Step Pydantic 数据模型
│   ├── registry.py        # 内存/SQLite 注册表、信任分动态计算引擎
│   ├── engine.py          # 本地确定性规则引擎与多智能体协作编排
│   ├── manifest.py        # Open Agentic Web 标准 manifest 生成与外部站点抓取
│   └── seed.py            # 6 个精选种子商家智能体
├── static/
│   ├── index.html         # 单页应用（市集、演示台、信任榜、跨站互联、设置）
│   ├── styles.css         # 暖色市集主题、无 CDN 依赖、纯 CSS 进度条与响应式布局
│   └── app.js             # 浏览器内 Agent Runtime、状态机、单步/暂停控制器
├── tests/
│   ├── test_api.py        # API 端点集成测试
│   ├── test_trust.py      # 信任评分边界与数学模型单元测试
│   └── test_engine.py     # 规则引擎与多智能体协同测试
├── requirements.txt
├── SPEC.md                # 赛事规格书
├── PLAN.md                # 实施规划文档
├── RESULT.md              # 成果与验收报告
└── README.md
```

---

## 快速上手 (Quickstart)

### 1. 环境准备
确保已安装 Python 3.10+。建议在虚拟环境或系统环境中安装依赖：

```bash
git clone https://github.com/Lightofwang/hackathon-devpost-open-agentic-web-2026.git
cd hackathon-devpost-open-agentic-web-2026
pip install -r requirements.txt
```

### 2. 一键启动服务
```bash
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

服务启动后：
- **Web 应用主页**：打开浏览器访问 [http://localhost:8000](http://localhost:8000)
- **Open Agentic Web 规范清单**：[http://localhost:8000/.well-known/agent-network.json](http://localhost:8000/.well-known/agent-network.json)
- **API 文档 (Swagger UI)**：[http://localhost:8000/docs](http://localhost:8000/docs)
- **健康检查**：[http://localhost:8000/api/health](http://localhost:8000/api/health)

---

## REST API 规范 (API Endpoints)

所有接口统一返回 `application/json; charset=utf-8`。

| 方法 | 路径 | 描述 |
|---|---|---|
| `GET` | `/.well-known/agent-network.json` | 获取符合 Open Agentic Web 规范的本站智能体清单 |
| `GET` | `/api/health` | 服务健康检查 |
| `GET` | `/api/agents` | 列出已注册智能体，支持 `?capability=` 与 `?q=` 搜索过滤 |
| `POST` | `/api/agents` | 注册新智能体门面（返回 201 与自动生成的 ID/Endpoint） |
| `GET` | `/api/agents/{agent_id}` | 获取单个智能体详情、验真原因、`catalog_digest` 摘要、熔断状态及三维信任评分细项 |
| `PATCH` | `/api/agents/{agent_id}` | 更新商家目录、价格区间、营业时间与能力（保留原 Endpoint 与验真分防绕过，并记录摘要变更） |
| `GET` | `/api/agents/{agent_id}/digest-history` | 查询商家 `catalog_digest` 变更历史与字段级差异（用于审计静默改价/改营业时间） |
| `GET` | `/api/price-priors` | 查询三层冷启动价格参考带（跨轮历史清洁中位价 + 已验真同行目录基准价） |
| `POST` | `/api/agents/{agent_id}/verify` | 实时重新验真节点端点与 Manifest SHA-256 签名并更新信任分 |
| `POST` | `/api/agents/{agent_id}/probe` | 发起单次只读健康探测，恢复已修复节点或按指数退避升级冷却 |
| `POST` | `/api/agents/{agent_id}/invoke` | 调用指定智能体的某个具体能力（如 `price.quote`，本地签发 HMAC 报价收据） |
| `POST` | `/api/quotes/verify` | 核验 `price.quote` 的 HMAC-SHA256 报价收据完整性与有效期 |
| `GET` | `/api/discover?url=<URL>` | 抓取并解析外部 Open Agentic Web 节点的 manifest |
| `GET` | `/api/runs` | 查询最近协作证据账本（熔断拦截 / Schema 拒收 / 异常隔离 / 恢复计数 / 收据编号） |
| `POST` | `/api/runs` | 创建一次多智能体协作任务（比价/订单追踪/服务预约） |
| `GET` | `/api/runs/{run_id}` | 获取协作任务执行步骤时间线与最终决策成果 |
| `POST` | `/api/reset` | 重置数据库至初始 6 个种子商家状态 |

---

## 自动化测试 (Automated Testing)

在项目根目录运行全量测试套件：

```bash
python3 -m unittest discover -s tests -v
```

测试覆盖范围包括（共 59 项，全部使用隔离临时 SQLite 数据库，绝不污染演示数据）：
1. **信任评分、来源验真、目录摘要与报价收据测试 (`test_trust.py`)**：覆盖理想节点 (100分)、零调用新建节点 (95分)、全失败节点、极端延迟 (>2000ms 归零)、边界截断、Manifest SHA-256 签名防篡改、外部未验真端点降分、调用历史轨迹、连败 3 次触发熔断隔离、冷却期后半开探测恢复/再开启、指数退避冷却翻倍与上限封顶及恢复清零、旧版 SQLite 表自动迁移 `probe_failures`、`catalog_digest` 检测目录/营业时间静默变更、`catalog_digest_history` 字段级差异追踪、跨轮清洁历史/目录先验排除自身防锚定、`PATCH` 更新不绕过验真及 HMAC-SHA256 报价收据验签/篡改/过期校验；
2. **规则引擎、防投毒/冷启动防钓鱼共识与并发调度测试 (`test_engine.py`)**：验证同商品重复调用幂等性、商家自定义目录 (`catalog`) 单价/库存驱动、实付到手价（商品小计 + 运费，满 ¥99 包邮）排序、缺货降级与非法数量钳制、远程响应 Schema 防投毒校验与恶意负价节点熔断隔离、正价 `¥1` 钓鱼低价与 `¥2999` 天价虚标的价差漂移拦截、同行中位数共识隔离未入目录低价且不误杀 20% 正常折扣或目录低价商品、**冷启动孤立 `¥12` 钓鱼报价拦截与有界替补故障转移**、**伪造 HMAC 收据内联拒收（同时放行无签名正常外站）**、端到端正价钓鱼 HTTP 节点隔离、营业时间校验拦截非营业时段预约、订单前缀路由与熔断故障转移、低信任节点拦截，以及未验真节点不饿死已验真半开探测节点；
3. **API 端点与前端完整性集成测试 (`test_api.py`)**：使用隔离临时库与 FastAPI TestClient 全流程覆盖健康检查、带目录注册、`PATCH /api/agents/{id}` 更新与 Manifest `catalog_digest` 同步、`GET /api/agents/{id}/digest-history` 变更轨迹、`GET /api/price-priors` 冷启动参考带、排序检索、试调用、`POST /api/agents/{id}/verify` 实时 Manifest 验真与篡改检测、`POST /api/agents/{id}/probe` 主动只读探测恢复与退避升级、`POST /api/quotes/verify` 报价收据核验、`GET /api/runs` 协作证据账本、`/api/cross-invoke` 拦截恶意负价与伪造 HMAC 收据、Manifest 签名校验、信任历史曲线、一键生成 Partner Site B 跨站发现与调用、协作场景、SSR 首屏水合渲染及零 CDN / 零 emoji 图标检查。

---

## 评审与审计文档 (Documentation)

- [JUDGES.md](JUDGES.md) — 评委快速通道（零配置演示路径、一键启动、实验复现）
- [COVERAGE.md](COVERAGE.md) — 规格说明书逐条覆盖率审计报告（0 未完成项）
- [experiment.py](experiment.py) — 对照实验脚本（产出 [`experiment_results.json`](experiment_results.json)）
- [RESULT.md](RESULT.md) — 实施与验收结果报告

---

## 开源协议 (License)

本项目遵循开放源码协议开源发布，代码可在符合比赛规则的前提下自由分发与研究。


---

## 公开部署安全 (Public Deployment Safety)

- `POST /api/reset` 默认禁用（公开部署返回 403）。本地演示设 `AGENTBAZAAR_ENABLE_RESET=1` 启用，或设 `AGENTBAZAAR_RESET_TOKEN` 并以 `X-Reset-Token` 请求头调用。
- 跨站发现与远程调用（`/api/discover`、`/api/cross-invoke`）只放行公网 http/https 地址：DNS 解析结果逐一校验为公网 IP，私有/回环/链路本地地址与重定向到内网的跳转一律拦截。仅本地演示可用 `AGENTBAZAAR_ALLOW_PRIVATE_DISCOVERY=1` 放行本地地址，公开部署不要设置。
