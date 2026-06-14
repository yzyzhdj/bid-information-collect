"""统一字段提取器 (re-parse 脚本和 3 个采集器共用)"""
import re

# 关键修正: "万元" 必须先于 "万", 否则会截断
_VALUE_UNIT = r"(?:万元|万|元)(?:\s*整)?"

# 所有可能的预算键名
_BUDGET_KEYS = (
    r"(?:招标控制价|合同预估价|投标最高限价|最高投标限价|采购预算|项目总预算"
    r"|预算金额|项目预算|最高限价|投资额|预算|项目总投资|估算总投资|概算"
    r"|控制价|估算价|合同价格|限价)"
)

# 主 pattern: 适用于表格 key-value 提取后的 val
_TABLE_DATA_PATTERN = re.compile(
    r"[\d.,]+\s*" + _VALUE_UNIT
    + r"|人民币\s*[\d.,]+\s*(?:万元|万|元)?"
    + r"|￥\s*[\d.,]+\s*(?:万元|万|元)?"
)


def extract_budget_from_table_value(val):
    """从表格 key-value 中提取预算 (value 是类似 "人民币40.82万元" 的字符串)"""
    if not val:
        return None
    val = str(val).strip()
    m = _TABLE_DATA_PATTERN.search(val)
    if m:
        return re.sub(r"\s+", "", m.group(0).strip())
    # 兜底: 任意数字
    m2 = re.search(r"[\d.,]+", val)
    if m2:
        return m2.group(0).strip()
    return None


def extract_budget_from_text(text):
    """从纯文本中提取预算 (适用于 re-parse 脚本和 _extract_from_plain_text 兜底)"""
    if not text:
        return None

    # 1) 主 pattern: 键名[：:]\s*(人民币/RMB/￥)?\s*数字+单位
    patterns = [
        _BUDGET_KEYS + r"[：:]\s*(?:人民币|RMB|￥)?\s*([\d.,]+\s*" + _VALUE_UNIT + r")",
        _BUDGET_KEYS + r"[：:]?\s*\n?\s*(?:人民币|RMB|￥)?\s*([\d.,]+\s*" + _VALUE_UNIT + r")",
        # 控制价(元)：408200
        _BUDGET_KEYS + r"\(元\)[：:]?\s*([\d.,]+\s*元?)",
        # 无单位数字: 控制价:￥408200 / 控制价：1234
        _BUDGET_KEYS + r"[：:]\s*(?:人民币|RMB|￥)?\s*([\d.,]+)\s*(?:元|万元|整)?\s*$",
        # 投资额约 1234万元
        r"投资额约\s*([\d.,]+\s*万元)",
        r"投资约\s*([\d.,]+\s*万元)",
        r"项目投资[^：:]*?([\d.,]+\s*万元)",
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            return re.sub(r"\s+", "", m.group(1).strip())

    # 2) 兜底: 中标/成交金额
    m = re.search(r"(?:中标|成交).{0,4}金额[：:]*\s*\n?\s*([\d,]+\.?\d*\s*元)", text)
    if m:
        return m.group(1).strip()

    # 3) 兜底: 金额(元)：
    m = re.search(r"金额[（(]元[）)][：:]*\s*\n?\s*([\d,]+\.?\d*)", text)
    if m:
        return m.group(1).strip() + "元"

    return None


# 表 key 列表
BUDGET_KEYS_LIST = [
    "预算金额", "项目预算", "最高限价", "投标最高限价", "控制价",
    "招标控制价", "采购预算", "项目总预算", "投资额", "估算价",
    "合同价格", "概算", "最高投标限价", "控制价(元)", "最高控制价",
]
