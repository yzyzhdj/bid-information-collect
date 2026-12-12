# 招标信息采集系统

一个用于采集和管理招标信息的自动化系统，支持定时采集、数据存储和Web查询。

## 功能特性

- **多源采集**：支持多个招标网站数据采集
- **定时任务**：可配置的定时自动采集
- **数据存储**：MySQL数据库持久化存储
- **Web界面**：提供友好的数据查询和管理界面
- **附件管理**：支持招标附件下载和管理
- **数据统计**：提供多维度的数据统计功能

## 项目结构

```
bid_collector/
├── bid_collector/
│   ├── __init__.py
│   ├── config.py              # 配置文件
│   ├── main.py                # 主程序入口
│   ├── db/
│   │   ├── __init__.py
│   │   └── mysql_helper.py    # MySQL数据库操作
│   ├── spiders/
│   │   ├── __init__.py
│   │   ├── base.py            # 爬虫基类
│   │   ├── ccgp_spider.py     # 中国政府采购网爬虫
│   │   └── ggzy_spider.py     # 公共资源交易网爬虫
│   ├── web/
│   │   ├── __init__.py
│   │   ├── app.py             # Flask Web应用
│   │   └── templates/
│   │       └── index.html     # 前端页面
│   └── attachments/           # 附件存储目录
├── run.py                     # 快速启动脚本
├── start_web.py               # Web服务启动脚本
├── requirements.txt           # Python依赖
└── README.md
```

## 快速开始

### 1. 环境要求

- Python 3.7+
- MySQL 5.7+

### 2. 安装依赖

```bash
pip install -r bid_collector/requirements.txt
```

### 3. 配置数据库

在项目根目录创建 `.env` 文件，写入数据库与密钥配置（程序启动时自动加载）：

```ini
MYSQL_HOST=localhost
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=your_password
MYSQL_DATABASE=bid_data

# 代理IP Token (必填, 从 http://www.siyetian.com/member/whitelist.html 获取)
PROXY_TOKEN=your_proxy_token
```

> 密钥不再写死在 `bid_collector/config.py` 中，必须通过 `.env` 或环境变量提供。
> `PROXY_TOKEN` 缺失时程序会直接报错退出。

### 4. 初始化数据库

```bash
python run.py --init-db
```

### 5. 启动服务

#### 方式一：启动Web服务

```bash
python start_web.py
```

访问：http://127.0.0.1:5000

#### 方式二：启动定时采集任务

```bash
python run.py --schedule
```

默认每4小时执行一次采集任务。

#### 方式三：手动执行一次采集

```bash
# 运行所有采集器
python run.py

# 指定采集器
python run.py --spider ccgp

# 指定采集页数
python run.py --pages 10
```

## 配置说明

### 数据库配置

| 参数 | 说明 | 默认值 |
|------|------|--------|
| MYSQL_HOST | MySQL主机 | localhost |
| MYSQL_PORT | MySQL端口 | 3306 |
| MYSQL_USER | MySQL用户名 | root |
| MYSQL_PASSWORD | MySQL密码 | 无 (须在 .env 中配置) |
| MYSQL_DATABASE | 数据库名 | bid_data |

### 采集配置

| 参数 | 说明 | 默认值 |
|------|------|--------|
| REQUEST_DELAY | 请求延迟（秒） | 3 |
| REQUEST_TIMEOUT | 请求超时（秒） | 30 |
| MAX_RETRIES | 最大重试次数 | 3 |
| SCHEDULE_INTERVAL_HOURS | 定时采集间隔（小时） | 4 |

## 命令行参数

```bash
python run.py [OPTIONS]

选项:
  --spider TEXT     指定采集器 (ccgp/ggzy), 不指定则运行全部
  --pages INTEGER   每个采集器采集的最大页数 (默认5)
  --schedule        启用定时采集模式
  --init-db         仅初始化数据库
  --help            显示帮助信息
```

## API接口

### 获取招标列表

```
GET /api/bids?page=1&page_size=20&keyword=xxx
```

### 获取招标详情

```
GET /api/bids/<bid_id>
```

### 获取筛选条件

```
GET /api/filters
```

### 获取统计数据

```
GET /api/stats
```

### 下载附件

```
GET /api/attachments/<att_id>/download
```

## 数据表结构

### bid_info（招标信息表）
存储招标公告的基本信息

### bid_section（标段信息表）
存储招标标段详细信息

### bid_attachment（附件信息表）
存储招标附件信息

## 注意事项

1. 确保MySQL服务已启动并可正常连接
2. 首次使用请先运行 `--init-db` 初始化数据库
3. 定时采集模式会持续运行，按 Ctrl+C 可停止
4. 附件默认存储在 `bid_collector/attachments/` 目录下
