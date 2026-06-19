# -*- coding: utf-8 -*-
"""公告类型 与 采购分类 标准化工具

> 所有枚举值定义已迁移到 `bid_collector.db.enums`
> 本模块仅保留关键词映射和标准化函数, 作为业务逻辑层.
> 请通过 from bid_collector.db.enums import ... 访问枚举值.

设计原则:
- bid_type (公告类型): 描述标讯处于"什么阶段"或"什么性质"
                    例如: 招标公告/中标候选人公示/中标结果/合同公告/交易结果
- category (采购分类): 描述标的物"什么类型"
                     固定为 4 个值之一: 工程类/服务类/货物类/其他
- notice_nature (公告性质): 描述公告的"发布性质"
                     固定为 4 个值之一: 正常公告/变更公告/澄清公告/更正公告
                     与 bid_type 正交 - 任何业务分类(招标/中标/...)都可以配合任何
                     发布性质(正常/变更/澄清/更正).

三者独立, 不能互相替代. 所有 spider 应通过本模块统一处理.
"""

# 重新导出枚举值以保持向后兼容 - 单一来源在 bid_collector.db.enums
from bid_collector.db.enums import (
    BID_TYPE_VALUES, BID_TYPE_SET,
    NOTICE_NATURE_VALUES, NOTICE_NATURE_SET,
    CATEGORY_VALUES, CATEGORY_SET,
    is_valid_bid_type, is_valid_notice_nature, is_valid_category,
    filter_valid_bid_types, filter_valid_notice_natures, filter_valid_categories,
)

# 旧名兼容 (DEPRECATED - 请使用 db.enums)
ANNOUNCEMENT_TYPES = set(BID_TYPE_VALUES)   # 旧 alias
PROCUREMENT_CATEGORIES = set(CATEGORY_VALUES)  # 旧 alias

# 关键词 → 公告性质 (用于从名称推断)
_NOTICE_NATURE_KEYWORDS = {
    "变更公告": ["变更", "修改", "变动", "调整"],
    "澄清公告": ["澄清", "答疑", "说明", "解答", "答询", "问题答复"],
    "更正公告": ["更正", "勘误", "修正"],
}
# 注意: 正常公告是兜底, 无需关键词

# 关键词 → 采购分类 (用于从大类名称/项目类型推断)
_CATEGORY_KEYWORDS = {
    "工程": "工程类", "建设": "工程类", "施工": "工程类", "建造": "工程类",
    "房建": "工程类", "市政": "工程类", "土建": "工程类", "安装": "工程类",
    "服务": "服务类", "咨询": "服务类", "设计": "服务类", "监理": "服务类",
    "运营": "服务类", "维护": "服务类", "维修": "服务类", "保养": "服务类",
    "评估": "服务类", "审计": "服务类", "法律": "服务类", "保险": "服务类",
    "货": "货物类", "设备": "货物类", "材料": "货物类", "采购": "货物类",
    "物资": "货物类", "产品": "货物类", "软件": "货物类", "硬件": "货物类",
    "车辆": "货物类", "办公": "货物类", "家具": "货物类", "药品": "货物类",
}


def normalize_bid_type(value, fallback="招标公告"):
    """标准化 bid_type 值.

    接受各种合理的公告类型表述, 归一化为标准值. 若无法归一化, 返回原值(保留语义).

    防呆: 如果传入值是"采购分类"语义 (如 "工程类"), 说明调用方混淆了字段,
    此时返回 fallback 而不是原值, 避免错误数据入库.
    """
    if not value or not isinstance(value, str):
        return fallback
    v = value.strip()
    if not v:
        return fallback
    # 防呆: 检测是否误填为采购分类
    if v in PROCUREMENT_CATEGORIES:
        # 是采购分类值, 不是公告类型 - 用 fallback
        return fallback
    # 完全匹配
    if v in ANNOUNCEMENT_TYPES:
        return v
    # 包含关系匹配
    for std in ANNOUNCEMENT_TYPES:
        if std in v or v in std:
            return std
    # 兜底返回原值
    return v


def normalize_category(value, fallback="其他"):
    """标准化 category 值, 固定为 工程类/服务类/货物类/其他 之一.

    接受旧的枚举值 (如 "其他类"/"政府采购"/"工程类"), 通过关键词归一化.
    """
    if not value or not isinstance(value, str):
        return fallback
    v = value.strip()
    if v in PROCUREMENT_CATEGORIES:
        return v
    # 关键词匹配
    for kw, cat in _CATEGORY_KEYWORDS.items():
        if kw in v:
            return cat
    return fallback


def normalize_notice_nature(value, fallback="正常公告"):
    """标准化 notice_nature 值, 固定为 正常公告/变更公告/澄清公告/更正公告 之一.

    设计目标: notice_nature 只描述"发布性质" (是否变更/澄清/更正),
    不应包含业务分类语义 (招标/中标/...) - 业务分类应写入 bid_type.

    防呆: 如果传入值是 bid_type 语义 (如 "招标公告"/"中标结果"),
    说明调用方混淆了字段, 此时返回 fallback 而不是原值, 避免错误数据入库.

    接受各种合理的发布性质表述, 通过关键词归一化:
        "正常公告"  - 默认/兜底
        "变更公告"  - 内容变更
        "澄清公告"  - 答疑/说明 (含原"答疑澄清")
        "更正公告"  - 原文有误需更正
    """
    if not value or not isinstance(value, str):
        return fallback
    v = value.strip()
    if not v:
        return fallback
    # 已在标准集 - 直接返回
    if v in NOTICE_NATURE_VALUES:
        return v
    # 关键词匹配 (顺序: 变更 → 澄清 → 更正, 优先匹配变更/澄清/更正)
    for nat, keywords in _NOTICE_NATURE_KEYWORDS.items():
        for kw in keywords:
            if kw in v:
                return nat
    # 防呆: 检测是否误填为业务分类 (bid_type 语义)
    # 典型误用值: 招标公告/中标公告/中标候选人公示/中标结果/成交公告/招标计划/...
    bid_type_aliases = {
        "招标公告", "资格预审公告", "招标计划", "招标预公示", "招标文件",
        "招标变更", "答疑澄清", "变更公告",  # 注意"变更公告"既是 bid_type 也是 notice_nature
        "中标候选人公示", "中标结果公示", "中标结果", "中标公示", "中标公告",
        "成交结果", "成交公告", "成交公示", "结果公示",
        "交易公告", "交易结果", "合同公告", "终止公告", "其他",
    }
    if v in bid_type_aliases and v not in NOTICE_NATURE_VALUES:
        # 误填为业务分类, 兜底为正常公告
        return fallback
    # 兜底返回 fallback
    return fallback


def infer_category_from_num_prefix(categorynum, prefix_map=None):
    """根据 categorynum 前缀推断采购分类.

    参数:
        categorynum: 例如 "002001001" (工程建设) / "001002004" (政府采购)
        prefix_map: 自定义前缀映射, 默认提供常用映射:
            {
                "002001": "工程类",  # 工程建设 / 房建市政
                "002002": "其他",    # 政府采购 (政府采购内容多样, 兜底为"其他")
                "002003": "其他",    # 权益类
                "002004": "其他",    # 县区交易
                "002005": "工程类",  # 交通工程
                "002006": "工程类",  # 重大项目 (多为工程)
                "002007": "其他",    # 国企交易
                "001001": "工程类",  # 青海工程建设
                "001002": "货物类",  # 青海政府采购
            }
    """
    if not categorynum or not isinstance(categorynum, str):
        return "其他"
    if prefix_map is None:
        prefix_map = _DEFAULT_NUM_PREFIX_MAP
    prefix = categorynum[:6] if len(categorynum) >= 6 else categorynum
    return prefix_map.get(prefix, "其他")


# 默认的 categorynum 前 6 位 → 采购分类 映射
# 注意: 不同平台可能用同一前缀表示不同分类, 因此各 spider 建议传自己的 prefix_map
# 此默认 map 是"兜底", 适用于多数情况
_DEFAULT_NUM_PREFIX_MAP = {
    # 青海 (稳定, 不冲突)
    "001001": "工程类",  # 工程建设
    "001002": "货物类",  # 政府采购
    # 兰州 (002xxx 系列 涵盖多种业务)
    "002001": "工程类",  # 工程建设 / 房建市政
    "002002": "其他",    # 政府采购 (内容多样, 兜底)
    "002003": "其他",    # 权益类
    "002004": "其他",    # 县区交易
    "002005": "工程类",  # 交通工程
    "002006": "工程类",  # 重大项目
    "002007": "其他",    # 国企交易
}


def set_bid_type_category(record, bid_type=None, category=None,
                          notice_nature=None,
                          fallback_bid_type="招标公告", fallback_category="其他",
                          fallback_notice_nature="正常公告"):
    """在 record 字典中标准化设置 bid_type / category / notice_nature.

    这是统一入口, 所有 spider 应该在构建完 record 后调用本函数:
        from bid_collector.spiders.bid_type_helper import set_bid_type_category
        set_bid_type_category(record, bid_type=..., category=..., notice_nature=...)

    参数:
        record: 待修改的 bid 记录字典 (会原地修改)
        bid_type: 公告类型 (如 "招标公告", "中标候选人公示", "交易结果")
        category: 采购分类 (如 "工程类", "服务类", "货物类", "其他")
                  如果为 None, 尝试从 record.get("category") 推断
        notice_nature: 公告性质 (如 "正常公告", "变更公告", "澄清公告", "更正公告")
                       如果为 None, 尝试从 record.get("notice_nature") 推断
        fallback_bid_type: 当 bid_type 缺失时的兜底值
        fallback_category: 当 category 缺失时的兜底值
        fallback_notice_nature: 当 notice_nature 缺失/误填时的兜底值

    返回: 修改后的 record
    """
    # 1. bid_type: 必须为公告类型语义
    bt = bid_type if bid_type is not None else record.get("bid_type")
    record["bid_type"] = normalize_bid_type(bt, fallback=fallback_bid_type)

    # 2. category: 必须为采购分类语义
    cat = category if category is not None else record.get("category")
    record["category"] = normalize_category(cat, fallback=fallback_category)

    # 3. notice_nature: 必须为发布性质语义 (不能混入业务分类)
    nn = notice_nature if notice_nature is not None else record.get("notice_nature")
    record["notice_nature"] = normalize_notice_nature(nn, fallback=fallback_notice_nature)

    return record
