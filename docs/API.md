# 招标信息采集系统 - 对外 API v1 文档

> Base URL：`http://<host>:5000`
> 数据格式：JSON（UTF-8）
> 鉴权：API Key（Header `X-API-Key: <api_key>`）
> 限流：默认 1000 次/小时，响应头 `X-RateLimit-Limit` / `X-RateLimit-Remaining`

---

## 目录

1. [通用说明](#通用说明)
2. [字段总览（37 列）](#字段总览37-列)
3. [GET /api/v1/bids](#get-apiv1bids)
4. [GET /api/v1/bids/&lt;bid_id&gt;](#get-apiv1bidsbid_id)
5. [GET /api/v1/bids/search](#get-apiv1bidssearch)
6. [GET /api/v1/stats](#get-apiv1stats)
7. [GET /api/v1/filters](#get-apiv1filters)
8. [错误码参考](#错误码参考)
9. [调用示例](#调用示例)

---

## 通用说明

### 响应结构

所有接口统一返回：

```json
{
  "code": 0,
  "message": "success",
  "data": { ... }
}
```

### 鉴权与限流

| 项目 | 说明 |
|------|------|
| 必传 Header | `X-API-Key: <your_api_key>` |
| 限流维度 | 每个 Key 独立计数 |
| 默认限流 | 1000 次/小时 |
| 响应 Header | `X-RateLimit-Limit`（该 Key 的总配额）<br>`X-RateLimit-Remaining`（剩余次数） |
| 超限返回 | `code: 429`（由 `@authenticate_api_key` 装饰器处理） |

### 字段标准化说明

四个标讯分类字段**正交独立**，互不重叠：

| 字段 | 维度 | 取值范围 |
|------|------|----------|
| `bid_phase` | 业务阶段（**一级**） | **固定 2 值**：`招标` / `中标` |
| `bid_type` | 业务小类（**二级**） | **固定 12 值**：`招标预告` / `招标公告` / `意见征集` / `重新招标` / `信息变更` / `答疑公告` / `中标通知` / `开标公示` / `候选人公示` / `合同公告` / `废标公告` / `其他公告` |
| `category` | 采购分类 | **固定 4 值**：`工程类` / `服务类` / `货物类` / `其他` |
| `notice_nature` | 发布性质 | **固定 4 值**：`正常公告` / `变更公告` / `澄清公告` / `更正公告` |
| `industry` | 行业分类 | 自由文本（建筑/医疗/教育/交通 等，由系统按关键词自动归类） |
| `buyer_type` | 采购人类型 | `政府机关` / `事业单位` / `国有企业` / `其他` |

`/api/v1/filters` 返回的下拉选项**只包含标准值**——业务分类术语不会混入 `notice_natures`，发布性质术语不会混入 `bid_types`。

---

## 字段总览（38 列）

`bid_info` 表所有 38 个字段如下，**所有接口均已对外放出**（除内部去重键 `url_hash`）。

### 主键与基础信息

| 字段 | 类型 | 说明 | 返回接口 |
|------|------|------|----------|
| `id` | int | 主键 | 所有 |
| `source` | string | 数据来源（采集器名） | 列表 / 详情 / 搜索 / 父子关联 |
| `url` | string | 原文链接 | 列表 / 详情 / 搜索 / 父子关联 |
| `url_hash` | string | 内部去重 hash（**不对外**） | — |
| `title` | string | 公告标题 | 所有 |

### 业务标识

| 字段 | 类型 | 说明 | 返回接口 |
|------|------|------|----------|
| `project_number` | string | 项目编号 | 所有 |
| `bid_phase` | string | 业务阶段（**招标/中标**，一级分类） | 所有 |
| `bid_type` | string | 业务小类（**12 个标准值**，详见 [业务小类枚举](#业务小类枚举)） | 所有 |
| `notice_nature` | string | 公告性质（发布性质） | 所有 |
| `category` | string | 采购分类 | 所有 |
| `industry` | string | 行业分类（自由文本） | 所有 |
| `bidding_method` | string | 招标方式 | 所有 |

### 采购人信息

| 字段 | 类型 | 说明 | 返回接口 |
|------|------|------|----------|
| `buyer` | string | 采购人/招标人 | 所有 |
| `buyer_type` | string | 采购人类型 | 所有 |
| `buyer_contact` | string | 采购人联系方式（电话/联系人） | 所有 |
| `buyer_address` | string | 采购人地址 | 所有 |
| `buyer_profile` | text | 采购单位概况（DeepSeek 补全，详见 [采购单位概况](#采购单位概况)） | 所有 |

### 代理机构信息

| 字段 | 类型 | 说明 | 返回接口 |
|------|------|------|----------|
| `agent` | string | 招标代理机构 | 所有 |
| `agent_contact` | string | 代理机构联系方式 | 所有 |
| `agent_address` | string | 代理机构地址 | 所有 |

### 中标人信息

| 字段 | 类型 | 说明 | 返回接口 |
|------|------|------|----------|
| `winner` | string | 中标人/供应商 | 所有 |
| `winner_contact` | string | 中标人联系方式 | 所有 |
| `winner_profile` | text | 中标单位概况（DeepSeek 补全） | 所有 |
| `win_amount` | string | 中标金额 | 所有 |
| `transaction_result` | text | 中标结果详情（**仅详情接口**返回，正文很大） | 详情 |

### 金额与时间

| 字段 | 类型 | 说明 | 返回接口 |
|------|------|------|----------|
| `budget` | string | 预算金额（统一为 "X.X万元" 格式） | 所有 |
| `max_price` | string | 最高限价 | 所有 |
| `deadline` | string | 报名/投标截止时间 | 所有 |
| `open_bid_time` | string | 开标时间 | 所有 |
| `publish_date` | date | 发布日期 | 所有 |
| `doc_get_time` | string | 标书获取时间 | 所有 |
| `created_at` | datetime | 入库时间 | 所有 |
| `updated_at` | datetime | 更新时间 | 所有 |

### 监管与正文

| 字段 | 类型 | 说明 | 返回接口 |
|------|------|------|----------|
| `content` | longtext | 完整正文（**仅详情接口**返回） | 详情 |
| `parent_id` | int | 关联父公告（变更/中标关联） | 所有 |

### 关联数据（仅详情接口）

| 字段 | 类型 | 说明 |
|------|------|------|
| `sections` | array | 标讯章节（`bid_section` 表），按 id 排序 |
| `attachments` | array | 附件列表（`bid_attachment` 表），含 `download_url` |
| `parent_bid` | object | 父公告完整字段（若 `parent_id` 非空） |
| `child_bids` | array | 子公告列表（变更/中标关联公告），含全部业务字段 |

### 采购单位概况

`buyer_profile` 和 `winner_profile` 是由 DeepSeek 异步补全的字段：

- **入库后**自动触发（`base.py::save_bid` 末尾，异步线程）
- **多变体查询**：全名 → 去"公司/有限/集团"后缀 → 去"中国/青海/西宁"前缀，命中率 88%
- **磁盘缓存**：按变体名 MD5 缓存 30 天
- **未找到时**返回空字符串（前端显示"暂无公开信息"）

### 业务小类枚举

`bid_type` 字段采用**两级分类**体系：

#### 一级：`bid_phase`（业务阶段，2 个值）

| 值 | 含义 |
|----|------|
| `招标` | 招标阶段（含预告/公告/答疑/变更/重新招标） |
| `中标` | 中标/成交阶段（含通知/公示/合同/废标） |

#### 二级：`bid_type`（业务小类，12 个值）

| 业务阶段 | 业务小类 | 说明 |
|----------|----------|------|
| 招标 | `招标预告` | 招标计划 / 预公示 / 项目预告 |
| 招标 | `招标公告` | 正式招标公告 / 资审合并公告 / 招标文件 |
| 招标 | `意见征集` | 资格预审公告 / 需求意见 |
| 招标 | `重新招标` | 流标后重新招标 / 二次招标 |
| 招标 | `信息变更` | 内容变更 / 延期 / 取消部分标段 |
| 招标 | `答疑公告` | 答疑 / 澄清 / 问题答复 |
| 中标 | `中标通知` | 公示期满后正式发出中标通知 |
| 中标 | `开标公示` | 开标过程 / 开标记录公示 |
| 中标 | `候选人公示` | 中标候选人 / 中标公示 |
| 中标 | `合同公告` | 合同签订 / 合同公示 / 合同备案 |
| 中标 | `废标公告` | 废标 / 终止 / 流标 |
| 中标 | `其他公告` | 成交公告 / 成交公示 / 交易公告 / 兜底 |

> 旧 27+ 个 `bid_type` 值已通过 `LEGACY_BID_TYPE_MAP` 自动归并为 12 个标准值。

---

## GET /api/v1/bids

招标信息列表，支持多维筛选 + 分页 + 排序。

### Query 参数

| 参数 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `page` | int | 1 | 页码（≥1） |
| `page_size` | int | 20 | 每页条数（1-100） |
| `keyword` | string | - | 模糊匹配 title/buyer/agent |
| `source` | string | - | 数据来源精确匹配 |
| `bid_phase` | string | - | 业务阶段（`招标` / `中标`） |
| `bid_type` | string | - | 业务小类（12 个标准值之一） |
| `notice_nature` | string | - | 公告性质（白名单枚举） |
| `category` | string | - | 采购分类（白名单枚举） |
| `industry` | string | - | 行业分类（白名单枚举） |
| `buyer_type` | string | - | 采购人类型 |
| `bidding_method` | string | - | 招标方式 |
| `province` | string | - | 省份 |
| `city` | string | - | 城市 |
| `buyer` | string | - | 采购人模糊匹配 |
| `publish_date_start` | date | - | 发布起始日期 `YYYY-MM-DD` |
| `publish_date_end` | date | - | 发布结束日期 |
| `sort_by` | string | `publish_date` | 可选：`id` / `publish_date` / `created_at` |
| `sort_order` | string | `desc` | 可选：`asc` / `desc` |

> **注意**：`bid_phase` / `bid_type` / `notice_nature` / `category` / `industry` 启用了**白名单校验**，非法值返回 `code: 400`。

### 返回字段

列表项**包含 34 个业务字段**（排除 `content` / `transaction_result` / `url_hash`，这 3 个字段仅在详情接口返回以避免响应过大）。

### 响应示例

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      {
        "id": 26,
        "source": "青海省公共资源交易平台",
        "url": "https://www.qhggzyjy.gov.cn/...",
        "title": "三江源国家公园科技支撑创新平台项目-工艺设备采购标段一",
        "project_number": "E6301000076062497001001",
        "buyer": "中国科学院西北高原生物研究所",
        "buyer_type": "事业单位",
        "buyer_contact": "张老师 0971-6143038",
        "buyer_address": "青海省西宁市城西区新宁路 23 号",
        "buyer_profile": "中国科学院西北高原生物研究所（以下简称西北高原所）...",
        "agent": "青海诚鑫招标有限公司",
        "agent_contact": "何女士 0971-685277",
        "agent_address": "西宁市城中区...",
        "deadline": "2026年07月09日10时00分",
        "budget": "1680.0万元",
        "max_price": null,
        "publish_date": "2026-06-18T20:36:00",
        "bidding_method": "公开招标",
        "notice_nature": "正常公告",
        "bid_phase": "招标",
        "bid_type": "招标公告",
        "category": "工程类",
        "industry": "工程建筑",
        "open_bid_time": "2026年07月09日10时00分",
        "province": "青海省",
        "city": "西宁市",
        "parent_id": null,
        "winner": null,
        "winner_contact": null,
        "winner_profile": null,
        "win_amount": null,
        "doc_get_time": null,
        "created_at": "2026-06-19T00:30:00",
        "updated_at": "2026-06-19T00:30:00"
      }
    ],
    "pagination": {
      "total": 258,
      "page": 1,
      "page_size": 20,
      "total_pages": 13
    }
  }
}
```

---

## GET /api/v1/bids/&lt;bid_id&gt;

单条招标详情，**包含全部 38 个字段**（仅隐藏内部去重键 `url_hash`）+ 章节 + 附件 + 父子关联。

### Path 参数

| 参数 | 类型 | 说明 |
|------|------|------|
| `bid_id` | int | 招标信息主键 ID |

### 响应字段

详情返回 37 个业务字段（不含 `url_hash`）+ 4 类关联数据：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": 26,
    "source": "青海省公共资源交易平台",
    "url": "https://www.qhggzyjy.gov.cn/...",
    "title": "三江源国家公园科技支撑创新平台项目-工艺设备采购标段一",
    "project_number": "E6301000076062497001001",
    "buyer": "中国科学院西北高原生物研究所",
    "buyer_type": "事业单位",
    "buyer_contact": "张老师 0971-6143038",
    "buyer_address": "青海省西宁市城西区新宁路 23 号",
    "buyer_profile": "中国科学院西北高原生物研究所...",
    "agent": "青海诚鑫招标有限公司",
    "agent_contact": "何女士 0971-685277",
    "agent_address": "西宁市城中区...",
    "deadline": "2026年07月09日10时00分",
    "budget": "1680.0万元",
    "max_price": null,
    "publish_date": "2026-06-18T20:36:00",
    "bidding_method": "公开招标",
    "notice_nature": "正常公告",
    "bid_type": "招标公告",
    "category": "工程类",
    "industry": "工程建筑",
    "open_bid_time": "2026年07月09日10时00分",
    "province": "青海省",
    "city": "西宁市",
    "parent_id": null,
    "content": "项目概况正文...",
    "transaction_result": null,
    "winner": null,
    "winner_contact": null,
    "winner_profile": null,
    "win_amount": null,
    "doc_get_time": null,
    "created_at": "2026-06-19T00:30:00",
    "updated_at": "2026-06-19T00:30:00",
    "sections": [
      { "id": 1, "bid_id": 26, "title": "项目概况", "content": "...", "order_num": 1 }
    ],
    "attachments": [
      {
        "id": 10,
        "file_name": "招标文件.pdf",
        "original_url": "https://example.com/file.pdf",
        "file_size": 1024000,
        "file_type": "pdf",
        "download_url": "http://host/api/attachments/10/download"
      }
    ],
    "parent_bid": null,
    "child_bids": []
  }
}
```

### 错误

| code | message | HTTP |
|------|---------|------|
| 404 | 未找到该招标信息 | 404 |

---

## GET /api/v1/bids/search

全文搜索（在 title / buyer / agent / content / province / city 中模糊匹配）。

### Query 参数

| 参数 | 必填 | 默认 | 说明 |
|------|------|------|------|
| `keyword` | ✅ | - | 搜索关键字 |
| `page` | ❌ | 1 | 页码 |
| `page_size` | ❌ | 20 | 每页（1-100） |

### 返回字段

与 `/bids` 列表保持一致：**35 个业务字段**。

### 响应示例

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "keyword": "三江源",
    "items": [
      { "id": 26, "title": "三江源...", "buyer": "...", "winner": null, "win_amount": null, "...": "..." }
    ],
    "pagination": {
      "total": 1,
      "page": 1,
      "page_size": 20,
      "total_pages": 1
    }
  }
}
```

### 错误

| code | message | HTTP |
|------|---------|------|
| 400 | 请提供keyword参数 | 400 |

---

## GET /api/v1/stats

统计概览（比公共版更详细，含省份 Top20）。

### 响应示例

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "total": 258,
    "today": 12,
    "by_source": [
      { "source": "中国政府采购网", "cnt": 80 },
      { "source": "全国公共资源交易平台", "cnt": 60 }
    ],
    "by_type": [
      { "bid_type": "招标公告", "cnt": 120 },
      { "bid_type": "中标公告", "cnt": 80 }
    ],
    "by_province": [
      { "province": "北京市", "cnt": 30 },
      { "province": "上海市", "cnt": 25 }
    ]
  }
}
```

---

## GET /api/v1/filters

下拉筛选项（去重）。**所有维度都已对外**，含 9 类下拉。

### 响应示例

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "sources": ["中国政府采购网", "全国公共资源交易平台", "..."],
    "notice_natures": ["正常公告", "变更公告", "澄清公告", "更正公告"],
    "bidding_methods": ["公开招标", "邀请招标", "..."],
    "provinces": ["北京市", "上海市", "..."],
    "cities": ["北京市", "上海市", "..."],
    "bid_types": ["招标预告", "招标公告", "意见征集", "重新招标", "信息变更", "答疑公告", "中标通知", "开标公示", "候选人公示", "合同公告", "废标公告", "其他公告"],
    "bid_phases": ["招标", "中标"],
    "categories": ["工程类", "服务类", "货物类", "其他"],
    "industries": ["工程建筑", "医疗卫生", "..."],
    "buyer_types": ["政府机关", "事业单位", "国有企业", "其他"]
  }
}
```

---

## 错误码参考

| code | HTTP | 含义 | 触发场景 |
|------|------|------|----------|
| `0` | 200 | 成功 | 正常返回 |
| `1` | 500 | 通用业务错误 | 服务端异常，message 为 `str(e)` |
| `400` | 400 | 参数缺失/非法 | 缺少 `keyword`、`bid_type`/`notice_nature`/`category`/`industry` 非法值 等 |
| `401` | 401 | 鉴权失败 | 缺失 API Key、Key 无效、Key 已禁用 |
| `403` | 403 | 无权访问 | Key 已过期等 |
| `404` | 404 | 资源不存在 | `bid_id` 不存在 |
| `429` | 429 | 限流 | 超过 Key 的 `rate_limit` 配置 |

---

## 调用示例

### cURL

```bash
# 列表查询 (返回 35 个业务字段)
curl -H "X-API-Key: b0a8f3c2...x9y2" \
     "http://127.0.0.1:5000/api/v1/bids?page=1&page_size=10&bid_phase=招标&bid_type=招标公告"

# 详情 (返回 37 个业务字段 + sections + attachments + 父子关联)
curl -H "X-API-Key: b0a8f3c2...x9y2" \
     "http://127.0.0.1:5000/api/v1/bids/26"

# 全文搜索
curl -H "X-API-Key: b0a8f3c2...x9y2" \
     "http://127.0.0.1:5000/api/v1/bids/search?keyword=三江源"

# 多维筛选
curl -H "X-API-Key: b0a8f3c2...x9y2" \
     "http://127.0.0.1:5000/api/v1/bids?industry=工程建筑&province=青海省&budget_min=1000&page_size=50"

# 统计
curl -H "X-API-Key: b0a8f3c2...x9y2" \
     "http://127.0.0.1:5000/api/v1/stats"

# 筛选项
curl -H "X-API-Key: b0a8f3c2...x9y2" \
     "http://127.0.0.1:5000/api/v1/filters"
```

### Python

```python
import requests

API_KEY = "b0a8f3c2...x9y2"
BASE = "http://127.0.0.1:5000/api/v1"
headers = {"X-API-Key": API_KEY}

# 1. 列表 (35 字段)
r = requests.get(
    f"{BASE}/bids",
    headers=headers,
    params={
        "page": 1,
        "page_size": 20,
        "bid_phase": "招标",
        "bid_type": "招标公告",
        "industry": "工程建筑",
        "publish_date_start": "2026-06-01",
    },
    timeout=10,
)
r.raise_for_status()
data = r.json()
print(f"限流: {r.headers.get('X-RateLimit-Remaining')}/{r.headers.get('X-RateLimit-Limit')}")
print(f"共 {data['data']['pagination']['total']} 条")
for item in data["data"]["items"]:
    print(f"  [{item['id']}] {item['title']}")
    print(f"    采购: {item['buyer']} ({item.get('buyer_type')})")
    print(f"    预算: {item['budget']} | 行业: {item.get('industry')}")
    if item.get("buyer_profile"):
        print(f"    概况: {item['buyer_profile'][:60]}...")

# 2. 详情 (37 字段 + 4 类关联)
r = requests.get(f"{BASE}/bids/26", headers=headers, timeout=10)
detail = r.json()["data"]
print(f"\n标题: {detail['title']}")
print(f"业务阶段: {detail.get('bid_phase')} | 业务小类: {detail.get('bid_type')}")
print(f"正文长度: {len(detail.get('content') or '')}")
print(f"附件: {[a['file_name'] for a in detail['attachments']]}")
print(f"采购单位概况: {detail.get('buyer_profile', '暂无公开信息')[:80]}...")

# 3. 搜索
r = requests.get(
    f"{BASE}/bids/search",
    headers=headers,
    params={"keyword": "三江源", "page_size": 5},
    timeout=10,
)
results = r.json()["data"]["items"]
print(f"\n搜索到 {len(results)} 条结果")

# 4. 筛选项
r = requests.get(f"{BASE}/filters", headers=headers, timeout=10)
filters = r.json()["data"]
print(f"\n可选业务阶段: {filters['bid_phases']}")
print(f"\n可选业务小类: {len(filters['bid_types'])} 个 (含 12 个标准值)")
print(f"可选行业: {len(filters['industries'])} 个")
print(f"可选采购人类型: {filters['buyer_types']}")
```

### JavaScript (fetch)

```javascript
const API_KEY = "b0a8f3c2...x9y2";
const BASE = "http://127.0.0.1:5000/api/v1";

// 列表
const r = await fetch(`${BASE}/bids?page=1&page_size=20&bid_type=招标公告`, {
  headers: { "X-API-Key": API_KEY }
});
const { data } = await r.json();
console.log(`限流: ${r.headers.get("X-RateLimit-Remaining")}/${r.headers.get("X-RateLimit-Limit")}`);
console.log(`共 ${data.pagination.total} 条`);
data.items.forEach(item => {
  console.log(`  [${item.id}] ${item.title}`);
  console.log(`    采购: ${item.buyer} (${item.buyer_type}) | ${item.budget}`);
});

// 详情
const r2 = await fetch(`${BASE}/bids/26`, { headers: { "X-API-Key": API_KEY } });
const detail = (await r2.json()).data;
console.log(`\n采购单位概况: ${detail.buyer_profile || "暂无公开信息"}`);
```

---

## 接口速查

| 方法 | 路径 | 用途 | 返回字段数 |
|------|------|------|-----------|
| GET | `/api/v1/bids` | 列表查询（多维筛选/分页/排序） | 35 |
| GET | `/api/v1/bids/<id>` | 详情查询（含 sections/attachments/父子关联） | 37 + 4 类关联 |
| GET | `/api/v1/bids/search` | 全文搜索（按关键字） | 35 |
| GET | `/api/v1/stats` | 统计概览（总数/今日/按来源/按类型/按省份） | 4 |
| GET | `/api/v1/filters` | 筛选项字典（9 类下拉） | 9 |

---

## 变更日志

| 日期 | 版本 | 变更 |
|------|------|------|
| 2026-06-19 | 1.2 | **二级分类重构**：新增 `bid_phase` 字段（招标/中标），`bid_type` 收敛为 12 个标准小类（详见 [业务小类枚举](#业务小类枚举)）；列表/搜索 35 字段，详情 37 字段；提供 `_backfill_bid_phase.py` 自动迁移历史数据；filters 新增 `bid_phases` |
| 2026-06-19 | 1.1 | **所有 37 个字段对外放出**：列表/搜索 34 字段，详情 36 字段；filters 新增 cities / buyer_types；`/bids/<id>` 不再 pop url/source |
| 2026-06-16 | 1.0 | 初版：5 个接口，详情不返回 url/source |

---

> 文档生成时间：2026-06-19
> 覆盖接口数：5
> 覆盖字段数：38 (含新增 bid_phase)
