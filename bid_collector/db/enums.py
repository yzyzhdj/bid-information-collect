# -*- coding: utf-8 -*-
"""标讯系统枚举值集中定义 - 数据层单一来源 (Single Source of Truth)

所有标讯分类字段的标准值均在此定义. 数据库触发器、API 参数校验、
Spider 字段标准化均依赖本模块.

修改流程:
  1. 修改本文件 (Python 侧)
  2. 重跑迁移脚本以更新数据库触发器 (Database 侧)
  3. 更新 API 文档 (docs/API.md)

设计原则 (2 级分类):
  - bid_phase (业务阶段): 描述标讯处于"什么阶段"
                          固定 2 值: 招标 / 中标
  - bid_type (业务小类): 描述标讯在该阶段下的"具体类型"
                         固定 12 值, 详见 BID_TYPE_VALUES
  - category (采购分类): 描述标的物"什么类型"
                         固定 4 值: 工程类/服务类/货物类/其他
  - notice_nature (发布性质): 描述公告"如何发布"
                             固定 4 值: 正常公告/变更公告/澄清公告/更正公告
  - industry (行业分类): 描述标的所属行业 (24 个, 关键词自动分类)
                         与 bid_phase / bid_type / category / notice_nature 正交
四者正交独立, 互不重叠.
"""


# ============================================================
# 业务阶段 (bid_phase) - 一级分类 (固定 2 个)
# ============================================================
BID_PHASE_VALUES = [
    "招标",     # 招标阶段 (含预告/公告/答疑/变更/重新招标)
    "中标",     # 中标/成交阶段 (含通知/公示/合同/废标)
]


# ============================================================
# 业务小类 (bid_type) - 二级分类 (固定 12 个)
# ============================================================
# 招标阶段 6 个:
#   - 招标预告: 招标计划 / 招标预公示 / 项目预告
#   - 招标公告: 正式发布的招标公告 / 资审合并公告 / 招标文件
#   - 意见征集: 资格预审公告 / 意见征求
#   - 重新招标: 流标后重新招标 / 二次招标 / 第三次招标
#   - 信息变更: 内容变更 / 延期 / 取消部分标段
#   - 答疑公告: 答疑 / 澄清 / 问题答复
# 中标阶段 6 个:
#   - 中标通知: 公示期满后正式发出中标通知
#   - 开标公示: 开标过程 / 开标记录公示
#   - 候选人公示: 中标候选人 / 中标公示
#   - 合同公告: 合同签订 / 合同公告 / 合同备案
#   - 废标公告: 废标 / 终止 / 流标
#   - 其他公告: 成交公告 / 成交公示 / 交易公告 / 兜底
BID_TYPE_VALUES = [
    # --- 招标阶段 (6) ---
    "招标预告",
    "招标公告",
    "意见征集",
    "重新招标",
    "信息变更",
    "答疑公告",
    # --- 中标阶段 (6) ---
    "中标通知",
    "开标公示",
    "候选人公示",
    "合同公告",
    "废标公告",
    "其他公告",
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
BID_PHASE_SET = frozenset(BID_PHASE_VALUES)
BID_TYPE_SET = frozenset(BID_TYPE_VALUES)
NOTICE_NATURE_SET = frozenset(NOTICE_NATURE_VALUES)
CATEGORY_SET = frozenset(CATEGORY_VALUES)
INDUSTRY_SET = frozenset(INDUSTRY_VALUES)


# ============================================================
# 业务小类 → 业务阶段 反向索引 (用于历史数据回填和入参推断)
# ============================================================
BID_TYPE_TO_PHASE = {
    # 招标阶段
    "招标预告": "招标",
    "招标公告": "招标",
    "意见征集": "招标",
    "重新招标": "招标",
    "信息变更": "招标",
    "答疑公告": "招标",
    # 中标阶段
    "中标通知": "中标",
    "开标公示": "中标",
    "候选人公示": "中标",
    "合同公告": "中标",
    "废标公告": "中标",
    "其他公告": "中标",
}


# ============================================================
# 校验函数
# ============================================================
def is_valid_bid_phase(value):
    """判断值是否为合法的 bid_phase."""
    return value in BID_PHASE_SET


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


def filter_valid_bid_phases(values):
    """过滤出合法的 bid_phase 值列表, 非法值丢弃."""
    if not values:
        return []
    return [v for v in values if v in BID_PHASE_SET]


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


def get_bid_phase_by_bid_type(bid_type):
    """根据 bid_type 反查 bid_phase. 未知值返回 None."""
    return BID_TYPE_TO_PHASE.get(bid_type)


# ============================================================
# 兼容性 shim - 为旧代码提供 re-export
# ============================================================
__all__ = [
    "BID_PHASE_VALUES", "BID_PHASE_SET", "is_valid_bid_phase", "filter_valid_bid_phases",
    "BID_TYPE_VALUES", "BID_TYPE_SET", "is_valid_bid_type", "filter_valid_bid_types",
    "BID_TYPE_TO_PHASE", "get_bid_phase_by_bid_type",
    "NOTICE_NATURE_VALUES", "NOTICE_NATURE_SET", "is_valid_notice_nature", "filter_valid_notice_natures",
    "CATEGORY_VALUES", "CATEGORY_SET", "is_valid_category", "filter_valid_categories",
    "INDUSTRY_VALUES", "INDUSTRY_SET", "is_valid_industry", "filter_valid_industries",
]
