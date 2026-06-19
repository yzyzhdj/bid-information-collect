# -*- coding: utf-8 -*-
"""标讯系统枚举值集中定义 - 数据层单一来源 (Single Source of Truth)

所有标讯分类字段的标准值均在此定义. 数据库触发器、API 参数校验、
Spider 字段标准化均依赖本模块.

修改流程:
  1. 修改本文件 (Python 侧)
  2. 重跑迁移脚本以更新数据库触发器 (Database 侧)
  3. 更新 API 文档 (docs/API.md)

设计原则:
  - bid_type (业务分类): 描述标讯处于"什么阶段" (招标/中标/...)
  - category (采购分类): 描述标的物"什么类型" (工程/服务/货物/...)
  - notice_nature (发布性质): 描述公告"如何发布" (正常/变更/澄清/更正)
三者正交独立, 互不重叠.
"""

# ============================================================
# 公告类型 (bid_type) - 业务分类
# ============================================================
BID_TYPE_VALUES = [
    # --- 招标阶段 ---
    "招标公告",         # 招标阶段 - 正式公告
    "资格预审公告",     # 招标阶段 - 资格预审
    "招标计划",         # 招标阶段 - 计划/预告
    "招标/资审公告",    # 招标阶段 - 合并通用
    "招标预公示",       # 招标阶段 - 预公示
    "招标文件",         # 招标阶段 - 文件
    # --- 变更/澄清 ---
    "招标变更",         # 招标阶段变更
    "答疑澄清",         # 答疑/澄清
    "澄清变更",         # 业务变更
    "变更公告",         # 任何阶段的变更 (业务分类)
    # --- 中标/成交阶段 ---
    "中标候选人公示",   # 中标阶段 - 候选人
    "中标结果公示",     # 中标阶段 - 结果公示
    "中标公告",         # 中标阶段 - 中标
    "中标公示",         # 中标阶段 - 公示
    "中标结果",         # 中标阶段 - 结果
    "中标变更",         # 中标阶段 - 变更
    "成交公告",         # 成交阶段 - 公告
    "成交公示",         # 成交阶段 - 公示
    "成交结果",         # 成交阶段 - 结果
    "结果公示",         # 结果 - 通用
    # --- 合同/终止 ---
    "合同公告",
    "终止公告",
    # --- 公共资源交易平台统一值 ---
    "交易公告",
    "交易结果",
    # --- 开标 ---
    "已开标(无详情)",
    # --- 兜底 ---
    "正常公告",
    "其它",
    "其他",
    "其他类",
]

# ============================================================
# 公告性质 (notice_nature) - 发布性质 (固定 4 个)
# ============================================================
NOTICE_NATURE_VALUES = [
    "正常公告",   # 默认/兜底 - 首次发布
    "变更公告",   # 内容/时间/地点等发生变更
    "澄清公告",   # 对疑问/质疑的答复/说明
    "更正公告",   # 原文有误, 发文更正
]

# ============================================================
# 采购分类 (category) - 标的物类型 (固定 4 个)
# ============================================================
CATEGORY_VALUES = [
    "工程类",     # 工程建设/施工
    "服务类",     # 咨询/设计/监理/服务
    "货物类",     # 设备/材料/产品
    "其他",       # 不属于以上
]

# ============================================================
# 行业分类 (industry) - 标的所属行业 (24 个, 关键词自动分类)
# ============================================================
INDUSTRY_VALUES = [
    "工程建筑",     # 房屋建筑/土建
    "办公文教",     # 办公用品/教学设备
    "医疗卫生",     # 医院/医疗设备/医药
    "服务采购",     # 通用服务类
    "机械设备",     # 机床/起重/电梯
    "水利水电",     # 水电站/水利工程
    "能源化工",     # 电力/石化/煤炭
    "弱电安防",     # 安防/视频监控/门禁
    "信息技术",     # 软件/IT/信息系统
    "交通运输",     # 道路/桥梁/车辆
    "市政基建",     # 城市基础设施
    "农林牧渔",     # 农业/林业/畜牧业
    "政府部门",     # 政府机关采购
    "日用百货",     # 日常用品
    "材料配件",     # 原材料/配件
    "通讯电子",     # 通信/电子
    "仪器仪表",     # 测量/分析仪器
    "环保绿化",     # 环保/绿化/环卫
    "服装布料",     # 服装/纺织品
    "制造生成",     # 制造/生产
    "家居建材",     # 家具/装饰/建材
    "食品饮品",     # 食品/饮料
    "债券发行",     # 债券/金融
    "其他",         # 不属于以上
]

# ============================================================
# 快速查找 set
# ============================================================
BID_TYPE_SET = frozenset(BID_TYPE_VALUES)
NOTICE_NATURE_SET = frozenset(NOTICE_NATURE_VALUES)
CATEGORY_SET = frozenset(CATEGORY_VALUES)
INDUSTRY_SET = frozenset(INDUSTRY_VALUES)


# ============================================================
# 校验函数
# ============================================================
def is_valid_bid_type(value):
    """判断值是否为合法的 bid_type."""
    return value in BID_TYPE_SET


def is_valid_notice_nature(value):
    """判断值是否为合法的 notice_nature."""
    return value in NOTICE_NATURE_SET


def is_valid_category(value):
    """判断值是否为合法的 category."""
    return value in CATEGORY_SET


def is_valid_industry(value):
    """判断值是否为合法的 industry."""
    return value in INDUSTRY_SET


def filter_valid_bid_types(values):
    """过滤出合法的 bid_type 值列表, 非法值丢弃."""
    if not values:
        return []
    return [v for v in values if v in BID_TYPE_SET]


def filter_valid_notice_natures(values):
    """过滤出合法的 notice_nature 值列表, 非法值丢弃."""
    if not values:
        return []
    return [v for v in values if v in NOTICE_NATURE_SET]


def filter_valid_categories(values):
    """过滤出合法的 category 值列表, 非法值丢弃."""
    if not values:
        return []
    return [v for v in values if v in CATEGORY_SET]


def filter_valid_industries(values):
    """过滤出合法的 industry 值列表, 非法值丢弃."""
    if not values:
        return []
    return [v for v in values if v in INDUSTRY_SET]


# ============================================================
# 兼容性 shim - 为旧代码提供 re-export
# ============================================================
__all__ = [
    "BID_TYPE_VALUES", "BID_TYPE_SET", "is_valid_bid_type", "filter_valid_bid_types",
    "NOTICE_NATURE_VALUES", "NOTICE_NATURE_SET", "is_valid_notice_nature", "filter_valid_notice_natures",
    "CATEGORY_VALUES", "CATEGORY_SET", "is_valid_category", "filter_valid_categories",
    "INDUSTRY_VALUES", "INDUSTRY_SET", "is_valid_industry", "filter_valid_industries",
]
