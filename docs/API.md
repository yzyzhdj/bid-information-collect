# 招标信息采集系统 - 对外 API v1 文档

> Base URL：`http://<host>:5000`
> 数据格式：JSON（UTF-8）
> 鉴权：API Key（Header `X-API-Key: <api_key>`）
> 限流：默认 1000 次/小时，响应头 `X-RateLimit-Limit` / `X-RateLimit-Remaining`

---

## 目录

1. [通用说明](#通用说明)
2. [GET /api/v1/bids](#get-apiv1bids)
3. [GET /api/v1/bids/&lt;bid_id&gt;](#get-apiv1bidsbid_id)
4. [GET /api/v1/bids/search](#get-apiv1bidssearch)
5. [GET /api/v1/stats](#get-apiv1stats)
6. [GET /api/v1/filters](#get-apiv1filters)
7. [错误码参考](#错误码参考)
8. [调用示例](#调用示例)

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

三个标讯分类字段**正交独立**，互不重叠：

| 字段 | 维度 | 取值范围 |
|------|------|----------|
| `bid_type` | 业务分类 | `招标公告` / `中标候选人公示` / `中标公告` / `中标结果公示` / `交易公告` / `成交公示` / `招标计划` / `资格预审公告` 等 |
| `category` | 采购分类 | **固定 4 值**：`工程类` / `服务类` / `货物类` / `其他` |
| `notice_nature` | 发布性质 | **固定 4 值**：`正常公告` / `变更公告` / `澄清公告` / `更正公告` |

`/api/v1/filters` 返回的下拉选项**只包含标准值**——业务分类术语不会混入 `notice_natures`，发布性质术语不会混入 `bid_types`。

### 通用字段 `bid_info`

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | int | 主键 |
| `source` | string | 数据来源（采集器名） |
| `title` | string | 公告标题 |
| `url` | string | 原文链接（仅 `/bids` 列表返回，详情不返回） |
| `project_number` | string | 项目编号 |
| `buyer` | string | 采购人/招标人 |
| `buyer_contact` | string | 采购人联系方式 |
| `agent` | string | 代理机构 |
| `agent_contact` | string | 代理机构联系方式 |
| `budget` | decimal | 预算金额 |
| `win_amount` | decimal | 中标金额 |
| `winner` | string | 中标人/供应商 |
| `winner_contact` | string | 中标人联系方式 |
| `bidding_method` | string | 招标方式 |
| `notice_nature` | string | 公告性质（发布性质），固定 4 值之一：`正常公告` / `变更公告` / `澄清公告` / `更正公告` |
| `bid_type` | string | 公告类型（业务分类），例：`招标公告` / `中标候选人公示` / `中标公告` / `中标结果公示` / `交易公告` / `成交公示` / `招标计划` / `资格预审公告` |
| `category` | string | 采购分类（标的物类型），固定 4 值之一：`工程类` / `服务类` / `货物类` / `其他` |
| `publish_date` | date | 发布日期 |
| `deadline` | date | 报名截止 |
| `open_bid_time` | datetime | 开标时间 |
| `province` | string | 省份 |
| `city` | string | 城市 |
| `parent_id` | int | 关联父公告（变更/中标关联） |
| `created_at` | datetime | 入库时间 |
| `updated_at` | datetime | 更新时间 |
| `content` | text | 正文（仅详情返回） |
| `transaction_result` | text | 中标结果详情（仅详情返回） |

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
| `bid_type` | string | - | 业务分类 |
| `notice_nature` | string | - | 公告性质 |
| `bidding_method` | string | - | 招标方式 |
| `province` | string | - | 省份 |
| `city` | string | - | 城市 |
| `buyer` | string | - | 采购人模糊匹配 |
| `publish_date_start` | date | - | 发布起始日期 `YYYY-MM-DD` |
| `publish_date_end` | date | - | 发布结束日期 |
| `sort_by` | string | `id` | 可选：`id` / `publish_date` / `created_at` |
| `sort_order` | string | `desc` | 可选：`asc` / `desc` |

### 响应示例

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "items": [
      {
        "id": 221,
        "title": "XX项目招标公告",
        "project_number": "ZB-2026-001",
        "buyer": "某采购单位",
        "buyer_contact": "010-12345678",
        "agent": "某代理公司",
        "agent_contact": "010-87654321",
        "deadline": "2026-07-01",
        "budget": 5000000.00,
        "publish_date": "2026-06-16",
        "bidding_method": "公开招标",
        "notice_nature": "招标公告",
        "bid_type": "招标公告",
        "open_bid_time": "2026-07-02T09:30:00",
        "province": "北京市",
        "city": "市辖区",
        "winner": null,
        "win_amount": null,
        "created_at": "2026-06-16T12:00:00",
        "updated_at": "2026-06-16T12:00:00"
      }
    ],
    "pagination": {
      "total": 221,
      "page": 1,
      "page_size": 20,
      "total_pages": 12
    }
  }
}
```

---

## GET /api/v1/bids/&lt;bid_id&gt;

单条招标详情（含章节、附件、父子关联）。

### Path 参数

| 参数 | 类型 | 说明 |
|------|------|------|
| `bid_id` | int | 招标信息主键 ID |

### 响应示例

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "id": 1,
    "title": "XX项目招标公告",
    "project_number": "ZB-2026-001",
    "buyer": "某采购单位",
    "buyer_contact": "010-12345678",
    "agent": "某代理公司",
    "agent_contact": "010-87654321",
    "budget": 5000000.00,
    "publish_date": "2026-06-16",
    "bidding_method": "公开招标",
    "supervisor": "XX监督部门",
    "notice_nature": "招标公告",
    "bid_type": "招标公告",
    "category": "工程",
    "open_bid_time": "2026-07-02T09:30:00",
    "province": "北京市",
    "city": "市辖区",
    "content": "正文内容...",
    "transaction_result": null,
    "winner": "某供应商",
    "win_amount": 4800000.00,
    "winner_contact": "010-11112222",
    "parent_id": null,
    "created_at": "2026-06-16T12:00:00",
    "updated_at": "2026-06-16T12:00:00",
    "sections": [
      { "id": 1, "bid_id": 1, "title": "项目概况", "content": "..." }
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
    "child_bids": [
      { "id": 2, "title": "中标结果公告", "bid_type": "中标公告", "winner": "...", "win_amount": 4800000.00, "publish_date": "2026-07-15" }
    ]
  }
}
```

> 注：详情接口**不返回** `url` 和 `source` 字段。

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

### 响应示例

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "keyword": "智慧城市",
    "items": [
      {
        "id": 1,
        "title": "智慧城市建设项目招标公告",
        "publish_date": "2026-06-16",
        "buyer": "...",
        "winner": "...",
        "win_amount": 12000000.00,
        "created_at": "2026-06-16T12:00:00"
      }
    ],
    "pagination": {
      "total": 8,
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
    "total": 221,
    "today": 12,
    "by_source": [
      { "source": "中国政府采购网", "cnt": 80 },
      { "source": "全国公共资源交易平台", "cnt": 60 },
      { "source": "江西省公共资源交易平台", "cnt": 50 }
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

下拉筛选项（去重）。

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
    "bid_types": ["中标候选人公示", "中标公告", "中标结果公示", "交易公告", "成交公示", "招标公告", "招标计划", "资格预审公告"],
    "categories": ["工程类", "服务类", "货物类", "其他"]
  }
}
```

---

## 错误码参考

| code | HTTP | 含义 | 触发场景 |
|------|------|------|----------|
| `0` | 200 | 成功 | 正常返回 |
| `1` | 500 | 通用业务错误 | 服务端异常，message 为 `str(e)` |
| `400` | 400 | 参数缺失/非法 | 缺少 `keyword`、`name` 为空、`rate_limit` 非正整数 等 |
| `401` | 401 | 鉴权失败 | 缺失 API Key、Key 无效、Key 已禁用 |
| `403` | 403 | 无权访问 | Key 已过期等 |
| `404` | 404 | 资源不存在 | `bid_id` 不存在 |
| `429` | 429 | 限流 | 超过 Key 的 `rate_limit` 配置 |

---

## 调用示例

### cURL

```bash
# 列表查询
curl -H "X-API-Key: b0a8f3c2...x9y2" \
     "http://127.0.0.1:5000/api/v1/bids?page=1&page_size=10&bid_type=中标公告"

# 详情
curl -H "X-API-Key: b0a8f3c2...x9y2" \
     "http://127.0.0.1:5000/api/v1/bids/1"

# 全文搜索
curl -H "X-API-Key: b0a8f3c2...x9y2" \
     "http://127.0.0.1:5000/api/v1/bids/search?keyword=智慧城市"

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

# 1. 列表
r = requests.get(
    f"{BASE}/bids",
    headers=headers,
    params={
        "page": 1,
        "page_size": 20,
        "bid_type": "中标公告",
        "publish_date_start": "2026-06-01",
    },
    timeout=10,
)
r.raise_for_status()
data = r.json()
print(f"限流: {r.headers.get('X-RateLimit-Remaining')}/{r.headers.get('X-RateLimit-Limit')}")
print(f"共 {data['data']['pagination']['total']} 条")
for item in data["data"]["items"]:
    print(f"  [{item['id']}] {item['title']} | 中标: {item.get('winner')} {item.get('win_amount')}")

# 2. 详情
r = requests.get(f"{BASE}/bids/1", headers=headers, timeout=10)
detail = r.json()["data"]
print(f"\n标题: {detail['title']}")
print(f"附件: {[a['file_name'] for a in detail['attachments']]}")
print(f"子公告数: {len(detail['child_bids'])}")

# 3. 搜索
r = requests.get(
    f"{BASE}/bids/search",
    headers=headers,
    params={"keyword": "智慧城市", "page_size": 5},
    timeout=10,
)
results = r.json()["data"]["items"]
print(f"\n搜索到 {len(results)} 条结果")
```

### JavaScript (fetch)

```javascript
const API_KEY = "b0a8f3c2...x9y2";
const BASE = "http://127.0.0.1:5000/api/v1";

// 列表
const r = await fetch(`${BASE}/bids?page=1&page_size=20&bid_type=中标公告`, {
  headers: { "X-API-Key": API_KEY }
});
const { data } = await r.json();
console.log(`限流: ${r.headers.get("X-RateLimit-Remaining")}/${r.headers.get("X-RateLimit-Limit")}`);
console.log(`共 ${data.pagination.total} 条`);
data.items.forEach(item => {
  console.log(`  [${item.id}] ${item.title}`);
});
```

---

## 接口速查

| 方法 | 路径 | 用途 |
|------|------|------|
| GET | `/api/v1/bids` | 列表查询（支持多维筛选/分页/排序） |
| GET | `/api/v1/bids/<id>` | 详情查询（含 sections/attachments/父子关联） |
| GET | `/api/v1/bids/search` | 全文搜索（按关键字） |
| GET | `/api/v1/stats` | 统计概览（总数/今日/按来源/按类型/按省份） |
| GET | `/api/v1/filters` | 筛选项字典（用于前端下拉） |

---

> 文档生成时间：2026-06-16
> 覆盖接口数：5
