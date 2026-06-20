# -*- coding: utf-8 -*-
"""公告类型 与 采购分类 标准化工具

> 所有枚举值定义已迁移到 `bid_collector.db.enums`
> 本模块仅保留关键词映射和标准化函数, 作为业务逻辑层.
> 请通过 from bid_collector.db.enums import ... 访问枚举值.

设计原则 (2 级分类):
- bid_phase (业务阶段): 描述标讯处于"什么阶段"
                       固定 2 值: 招标 / 中标
- bid_type (业务小类): 描述标讯在该阶段下的"具体类型"
                      固定 12 值, 详见 db.enums.BID_TYPE_VALUES
- category (采购分类): 描述标的物"什么类型"
                      固定 4 值: 工程类/服务类/货物类/其他
- notice_nature (公告性质): 描述公告的"发布性质"
                          固定 4 值: 正常公告/变更公告/澄清公告/更正公告
                          与 bid_phase / bid_type 正交.

四者独立, 不能互相替代. 所有 spider 应通过本模块统一处理.
"""

# 重新导出枚举值以保持向后兼容 - 单一来源在 bid_collector.db.enums
from bid_collector.db.enums import (
    BID_PHASE_VALUES, BID_PHASE_SET, BID_TYPE_VALUES, BID_TYPE_SET,
    BID_TYPE_TO_PHASE, get_bid_phase_by_bid_type,
    NOTICE_NATURE_VALUES, NOTICE_NATURE_SET,
    CATEGORY_VALUES, CATEGORY_SET,
    INDUSTRY_VALUES, INDUSTRY_SET,
    is_valid_bid_phase, is_valid_bid_type, is_valid_notice_nature, is_valid_category, is_valid_industry,
    filter_valid_bid_phases, filter_valid_bid_types,
    filter_valid_notice_natures, filter_valid_categories, filter_valid_industries,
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


# ============================================================
# 旧 bid_type 27+ 值 → 新 12 值 映射表 (用于回填历史数据)
# ============================================================
# 业务映射规则 (按"语义最近"归类):
#   旧"招标公告/招标文件/资审合并公告" → 新"招标公告"
#   旧"资格预审公告" → 新"意见征集" (资格预审的本质是意见征集)
#   旧"招标计划/招标预公示" → 新"招标预告"
#   旧"招标变更/变更公告" → 新"信息变更"
#   旧"答疑澄清/澄清变更" → 新"答疑公告"
#   旧"中标候选人公示/中标公示" → 新"候选人公示"
#   旧"中标公告/中标结果公示/中标结果/中标变更" → 新"中标通知"
#   旧"成交公告/成交公示/成交结果/结果公示/交易公告/交易结果" → 新"其他公告"
#   旧"合同公告" → 新"合同公告"
#   旧"终止公告" → 新"废标公告"
#   旧"已开标(无详情)" → 新"开标公示"
LEGACY_BID_TYPE_MAP = {
    # --- 招标阶段 ---
    "招标公告": "招标公告",
    "招标文件": "招标公告",
    "招标/资审公告": "招标公告",
    "资格预审公告": "意见征集",
    "招标计划": "招标预告",
    "招标预公示": "招标预告",
    "招标变更": "信息变更",
    "变更公告": "信息变更",
    "答疑澄清": "答疑公告",
    "澄清变更": "答疑公告",
    "重新招标": "重新招标",
    "二次招标": "重新招标",
    # --- 中标阶段 ---
    "中标候选人公示": "候选人公示",
    "中标公示": "候选人公示",
    "中标公告": "中标通知",
    "中标结果公示": "中标通知",
    "中标结果": "中标通知",
    "中标变更": "中标通知",
    "成交公告": "其他公告",
    "成交公示": "其他公告",
    "成交结果": "其他公告",
    "结果公示": "其他公告",
    "交易公告": "其他公告",
    "交易结果": "其他公告",
    "合同公告": "合同公告",
    "终止公告": "废标公告",
    "已开标(无详情)": "开标公示",
    # --- 兜底 ---
    "正常公告": "招标公告",
    "其它": "其他公告",
    "其他": "其他公告",
    "其他类": "其他公告",
}


# ============================================================
# 关键词 → bid_type 推断 (用于 spider 缺省时回退)
# ============================================================
# 注意: 这是兜底策略, spider 仍应尽量自己提供 bid_type.
# 顺序: 越靠前优先级越高 (越靠后 = 兜底)
_BID_TYPE_KEYWORDS = [
    # --- 招标阶段 ---
    ("招标预告", ["招标预告", "招标计划", "项目预告", "采购预告", "采购计划", "预公示", "预告"]),
    ("重新招标", ["重新招标", "二次招标", "第2次招标", "第三次招标", "再次招标", "流标后", "废标后重招"]),
    ("意见征集", ["意见征集", "意见征求", "意见反馈", "需求公示", "需求意见", "资格预审", "预审公告"]),
    ("信息变更", ["信息变更", "变更公告", "招标变更", "内容变更", "时间变更", "延期公告", "取消公告"]),
    ("答疑公告", ["答疑公告", "答疑", "澄清公告", "问题答复", "澄清说明", "答复", "问询答复"]),
    ("招标公告", ["招标公告", "公开招标", "邀请招标", "询价", "竞争性谈判", "竞争性磋商", "单一来源", "磋商公告", "谈判公告"]),

    # --- 中标阶段 ---
    ("废标公告", ["废标公告", "流标公告", "终止公告", "废标", "流标", "终止采购", "招标失败", "失败公告"]),
    ("合同公告", ["合同公告", "合同公示", "合同备案", "签订合同", "合同签订"]),
    ("候选人公示", ["候选人公示", "中标候选人", "候选人", "中标推荐", "评标结果"]),
    ("开标公示", ["开标公示", "开标记录", "开标公告", "开标情况"]),
    ("中标通知", ["中标通知", "中标通知书", "中标确认", "中标公告", "中标结果", "中标结果公示", "中标公示"]),
    ("其他公告", ["成交公告", "成交公示", "成交结果", "结果公示", "交易公告", "交易结果", "其他公告"]),
]


def normalize_bid_phase(value, fallback="招标"):
    """标准化 bid_phase 值.

    接受 '招标' / '中标' (或常见近义词), 归一化为 2 个标准值之一.
    """
    if not value or not isinstance(value, str):
        return fallback
    v = value.strip()
    if not v:
        return fallback
    # 已在标准集
    if v in BID_PHASE_SET:
        return v
    # 关键词兜底
    if "中标" in v or "成交" in v or "评标" in v or "候选" in v:
        return "中标"
    if "招标" in v or "采购" in v or "预告" in v or "变更" in v or "澄清" in v:
        return "招标"
    return fallback


def normalize_bid_type(value, fallback="招标公告"):
    """标准化 bid_type 值到 12 个标准小类之一.

    兼容:
      1. 已经是 12 个标准值之一 → 直接返回
      2. 旧 27+ 值 → 通过 LEGACY_BID_TYPE_MAP 映射
      3. 自由文本 → 通过 _BID_TYPE_KEYWORDS 关键词匹配
      4. 都不匹配 → 返回 fallback
    """
    if not value or not isinstance(value, str):
        return fallback
    v = value.strip()
    if not v:
        return fallback

    # 防呆: 检测是否误填为采购分类
    if v in PROCUREMENT_CATEGORIES:
        return fallback
    # 防呆: 检测是否误填为业务阶段
    if v in BID_PHASE_SET:
        # bid_phase 误填为 bid_type, 退回 fallback
        return fallback

    # 1) 已经是 12 个标准值
    if v in BID_TYPE_SET:
        return v

    # 2) 旧 27+ 值 → 12 值映射
    if v in LEGACY_BID_TYPE_MAP:
        return LEGACY_BID_TYPE_MAP[v]

    # 3) 关键词匹配 (顺序敏感: 越靠前 = 越具体)
    for std, keywords in _BID_TYPE_KEYWORDS:
        for kw in keywords:
            if kw in v:
                return std

    # 4) 兜底
    return fallback


def infer_bid_phase_from_bid_type(bid_type):
    """根据 bid_type 反推 bid_phase.

    Args:
        bid_type: 已标准化的 bid_type (12 值之一)

    Returns:
        "招标" | "中标" | None (未识别)
    """
    return get_bid_phase_by_bid_type(bid_type)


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
    bid_type_aliases = set(BID_TYPE_VALUES)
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
                          notice_nature=None, bid_phase=None,
                          fallback_bid_type="招标公告", fallback_category="其他",
                          fallback_notice_nature="正常公告", fallback_bid_phase="招标"):
    """在 record 字典中标准化设置 bid_phase / bid_type / category / notice_nature.

    这是统一入口, 所有 spider 应该在构建完 record 后调用本函数:
        from bid_collector.spiders.bid_type_helper import set_bid_type_category
        set_bid_type_category(record, bid_type=..., category=..., notice_nature=..., bid_phase=...)

    参数:
        record: 待修改的 bid 记录字典 (会原地修改)
        bid_phase: 业务阶段 (如 "招标", "中标"). 缺省时根据 bid_type 自动推断
        bid_type: 业务小类 (如 "招标公告", "候选人公示", "中标通知")
        category: 采购分类 (如 "工程类", "服务类", "货物类", "其他")
                  如果为 None, 尝试从 record.get("category") 推断
        notice_nature: 公告性质 (如 "正常公告", "变更公告", "澄清公告", "更正公告")
                       如果为 None, 尝试从 record.get("notice_nature") 推断
        fallback_*: 缺失时的兜底值

    返回: 修改后的 record
    """
    # 1. bid_type: 必须为 12 个标准公告类型语义
    bt = bid_type if bid_type is not None else record.get("bid_type")
    record["bid_type"] = normalize_bid_type(bt, fallback=fallback_bid_type)

    # 2. bid_phase: 业务阶段 (优先入参 > 从 bid_type 推断 > 兜底)
    if bid_phase:
        record["bid_phase"] = normalize_bid_phase(bid_phase, fallback=fallback_bid_phase)
    else:
        # 尝试从已标准化的 bid_type 推断
        record["bid_phase"] = infer_bid_phase_from_bid_type(record["bid_type"]) or fallback_bid_phase

    # 3. category: 必须为采购分类语义
    cat = category if category is not None else record.get("category")
    record["category"] = normalize_category(cat, fallback=fallback_category)

    # 4. notice_nature: 必须为发布性质语义 (不能混入业务分类)
    nn = notice_nature if notice_nature is not None else record.get("notice_nature")
    record["notice_nature"] = normalize_notice_nature(nn, fallback=fallback_notice_nature)

    return record
