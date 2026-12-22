import hashlib
import os
import re
import time
from datetime import datetime
import requests
from abc import ABC, abstractmethod
from loguru import logger
from bid_collector.config import HEADERS, REQUEST_DELAY, REQUEST_TIMEOUT, MAX_RETRIES, ATTACHMENT_DIR, ATTACHMENT_EXTENSIONS, ATTACHMENT_DOWNLOAD_ENABLED, ATTACHMENT_DOWNLOAD_DOMAINS, ATTACHMENT_DOWNLOAD_MAX_BYTES, PROXY_SPIDERS
from bid_collector.db.mysql_helper import db_manager


def _spider_key_from_class(cls) -> str:
    """采集器类名 -> main.py SPIDERS 注册表 key

    CcgpSpider -> ccgp, CcgpZcfgSpider -> ccgp_zcfg,
    GansuNhSpider -> gansu_nh, IndustryNewsSpider -> industry_news
    """
    name = cls.__name__
    if name.endswith("Spider"):
        name = name[:-len("Spider")]
    name = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
    return name


# 启用代理的采集器集合 (None=全部; PROXY_SPIDERS 留空表示全部)
_proxy_spider_cfg = PROXY_SPIDERS.strip()
PROXY_SPIDER_SET = None if not _proxy_spider_cfg else {
    s.strip() for s in _proxy_spider_cfg.split(",") if s.strip()
}


def _decode_html_entities(text):
    """将 HTML 实体还原成对应字符 (例如 &nbsp; → U+00A0, &amp; → &).

    关键场景:
    1. 标准: &nbsp; &amp; &quot; &lt; &gt; &#39; → 对应字符
    2. 双层转义: &amp;nbsp; &amp;amp; → 单层后再次 unescape
    3. 实际不存在的实体: &amp;xxx; → 保留 (不当成实体解)

    实现: 循环 unescape 直到字符串不再变化, 然后再 replace 兜底,
    避免依赖 html.unescape 对所有边界情况都正确.
    """
    if not text:
        return text
    try:
        from html import unescape
        # 1. 循环 unescape, 处理双层转义 (&amp;nbsp; → &nbsp; → U+00A0)
        prev = None
        cur = text
        for _ in range(5):  # 最多 5 次, 防止极端边界
            if cur == prev:
                break
            prev = cur
            cur = unescape(cur)
        # 2. 兜底: 直接 replace 常见实体的字面量
        cur = cur.replace("&nbsp;", " ")   # 不间断空格
        cur = cur.replace("&amp;", "&")
        cur = cur.replace("&quot;", '"')
        cur = cur.replace("&#39;", "'")
        cur = cur.replace("&#34;", '"')
        cur = cur.replace("&lt;", "<")
        cur = cur.replace("&gt;", ">")
        return cur
    except Exception:
        return text


def _strip_junk_meta(text):
    """清理元信息片段 + 空方括号.

    关键场景:
    1. 【&nbsp;信息时间：2026/06/18 22:00:50&nbsp; 阅读次数：<span></span>】 → 整体删除
    2. 【<a>我要打印</a>】 → 删除
    3. 空方括号 【】 / 【 】 / [] / [ ] / () / （） → 删除
    4. 孤立链接占位 <a style="...">XX</a> → 视上下文
    """
    if not text:
        return text
    import re
    # 1. 元信息片段: "【...(信息时间|阅读次数)...】" 整段删除
    text = re.sub(
        r"【\s*(?:[^】]*?(?:信息时间|阅读次数|发布时间|添加时间)[^】]*?)】",
        "",
        text,
        flags=re.DOTALL,
    )
    # 2. 整段: "【...<a>我要打印</a>...】" / "【...<a>关闭</a>...】" 删除
    text = re.sub(
        r"【\s*[^】]*?<a\b[^>]*>(?:[^<]|<(?!/a>))*?</a>\s*[^】]*?】",
        "",
        text,
        flags=re.DOTALL,
    )
    # 3. 空方括号 (含可选空白)
    text = re.sub(r"【\s*】", "", text)
    text = re.sub(r"\[\s*\]", "", text)
    text = re.sub(r"（\s*）", "", text)
    text = re.sub(r"<\s*>\s*<\s*/\s*>\s*", "", text)  # 空 span
    return text


def _extract_project_number_from_title(title):
    """从标题中提取项目编号.

    典型场景:
    - "xxx项目（项目编号：JXCXR2026-JC-012（03包））竞争性磋商采购结果公示"
    - "xxx采购项目(项目编号:SRZFCG-2026-072#)公开招标"
    - "xxx招标（项目编号：E6301000076062549001003）"
    - "[九江市本级]xxx（项目编号：JXCXR2026-JC-012）"

    规则:
    1. 优先匹配 "项目编号:xxx" 后面到 第一个右括号 ) 之前的内容
    2. 兼容中英文冒号
    3. 自动去掉收尾的 "（03包）" 这种分包子项
    """
    if not title:
        return None
    import re
    # 字符类: 项目编号只允许字母/数字/横线/下划线/井号/斜线
    # 预查: 遇到任何左括号 (英/中) / 空白 / 结束 都停 (防止吃进 "（03包）" 这种包号)
    # 这样取值只到 JXCXR2026-JC-012, 不会把包号带进来
    patterns = [
        # 优先: "项目编号:xxx"
        r"项目编号[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_#/]{3,60}?)(?=\s|[(（)）]|$)",
        # 兼容: "采购编号:xxx" / "招标编号:xxx"
        r"(?:采购编号|招标编号|标段编号)[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_#/]{3,60}?)(?=\s|[(（)）]|$)",
        # 兜底: "编号:xxx"
        r"编号[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_#/]{3,60}?)(?=\s|[(（)）]|$)",
    ]
    for pat in patterns:
        m = re.search(pat, title)
        if m:
            val = m.group(1).strip().rstrip(",，;；:：.。 ")
            if val and re.search(r"\d", val) and 3 <= len(val) <= 80:
                return val
    return None


# 机构后缀 (按长度降序, 优先匹配长后缀如"股份有限公司"而非"公司")
_ORG_SUFFIXES = [
    "股份有限公司", "有限责任公司", "有限公司", "公司",
    "分公司", "分行", "支行", "分院",
    "管理局", "管理处", "研究院", "研究所", "设计院",
    "职业技术学院", "职业学院", "幼儿园",
    "大学", "学院", "学校", "中学", "小学",
    "医院", "中心", "集团", "银行", "联社", "村委会",
    "镇政府", "乡政府", "县政府", "区政府", "市政府",
    "监狱", "分局",
    "局", "处", "站", "院", "队", "村", "镇", "县", "区",
]
# 后缀后面如果是这些字符开头, 说明机构名还没结束 (如"集团股份...")
_ORG_CONTINUE_CHARS = frozenset("股份有限集团分")

# 单字短后缀需要 lookbehind 约束, 防止误匹配普通词语
# 例: "处" 误匹配 "五处房产" (前面是数字"五")
# 例: "村" 误匹配 "三村五里" (前面是数字)
_SHORT_SUFFIXES = frozenset(["局", "处", "站", "院", "队", "村", "镇", "县", "区"])


def _extract_buyer_from_title(title):
    """从标题中提取采购单位 (兜底逻辑).

    适用于企业自主招标等正文无标准字段的场景.
    标题格式通常为 "机构名称 + 项目描述 + 公告类型".

    策略: 在标题中找所有以机构后缀结尾的子串,
    排除后缀后紧跟机构续接字符的情况 (如"集团股份"),
    **优先选择位置最早出现的候选** (因机构名通常在标题开头),
    当位置相同时取最长的匹配.
    短后缀 (处/局/站/院/队/村/镇/县/区) 增加约束:
      - 前一个字符不能是数字/中文数字 (排除"五处"/"三村")
      - 前缀长度限制为 1-15 字符 (避免跨越完整机构名, id=665887)
    关键修复 (id=665434): 优先最早出现, 避免"漳县三岔镇2026年特色旅居村..."
    误取"年特色旅居村" (项目描述) 而非"漳县三岔镇" (机构名).
    关键修复 (id=665887): 短后缀前缀限制 1-15 字符, 避免 lazy 正则跨越
    "有限公司" 等完整机构名去匹配远处的 "处/站/院" 等短后缀.
    例: "甘肃能化金昌能源化工开发有限公司年处理2万吨..." 中
    "处" 后缀若不限制前缀长度, 会匹配 "甘肃能化金昌能源化工开发有限公司年处" (18 chars),
    start=0, end=18, 与 "有限公司" (start=0, end=16) 同样 start, 长度更长, 会错误胜出.
    限制前缀 1-15 字符后, "处" 只能匹配 "年处" (start=16), 不会和 "有限公司" 竞争.
    """
    if not title:
        return None
    best = None
    best_start = None
    for suffix in _ORG_SUFFIXES:
        # 短后缀: "处/局/站/院/队/村/镇/县/区" 前面不能是数字/中文数字
        # 例: 排除 "五处房产" (五处), "三局公司" (三局)
        # 注意: lookbehind 必须放在"处"前, 而不是字符类前!
        # 错误写法: (?<!X)[\u4e00-\u9fa5]+?处  → lookbehind 检查字符类起点
        # 正确写法: [\u4e00-\u9fa5]+?(?<!X)处  → lookbehind 检查"处"的前一个字符
        # 关键修复 (id=665887): 短后缀前缀限制 1-15 字符, 避免跨越完整机构名
        if suffix in _SHORT_SUFFIXES:
            pattern = (
                r"[\u4e00-\u9fa5（）()]{1,15}?"
                + r"(?<![一二三四五六七八九十\d])"
                + re.escape(suffix)
            )
        else:
            # 常见后缀: 前缀限制 1-30 字符 (避免超长误匹配)
            pattern = r"[\u4e00-\u9fa5（）()]{1,30}?" + re.escape(suffix)
        for m in re.finditer(pattern, title):
            end = m.end()
            # 后缀后紧跟机构续接字符 → 机构名尚未结束, 跳过
            if end < len(title) and title[end] in _ORG_CONTINUE_CHARS:
                continue
            candidate = m.group()
            start = m.start()
            if len(candidate) < 2:
                continue
            # 关键修复: 优先选择位置最早的候选 (机构名通常在标题开头)
            # 同位置时取最长的
            if best is None or start < best_start or (start == best_start and len(candidate) > len(best)):
                best = candidate
                best_start = start
    return best


# ============================================================
# 行业分类 (industry) - 关键词自动分类
# ============================================================
# 24 个行业的关键词映射 (按优先级排序, 先匹配先生效)
# 关键: 关键词必须精准, 避免"农业"匹配"农业银行"等假阳性
_INDUSTRY_RULES = [
    # === 1. 医疗卫生 - 优先 (医院/卫生/医疗等) ===
    # 注意: 已移除 "120" 关键词, 因为太短容易误匹配 (URL/编号/宽度), 且实际医疗急救几乎不会出现在标题中
    # 注意: "检验" 也过于泛化 (检验检测机构 ≠ 医疗), 已移除
    ("医疗卫生",   ["医院", "卫生院", "卫生所", "卫生服务", "诊所", "医疗", "医药", "药品", "药械", "制药", "血站", "疾控中心", "防疫站", "护理", "病床", "病房", "门诊", "体检", "影像科", "X射线", "CT机", "核磁", "B超", "麻醉", "外科", "内科", "妇产", "儿科", "急救中心"]),

    # === 2. 信息技术 - 软件/系统/IT 平台 ===
    # 移除 "服务平台" (160+ 误匹配, 任何"就业/采购/管理"平台都中)
    ("信息技术",   ["软件开发", "软件采购", "信息系统", "政务系统", "业务系统", "管理系统", "数据平台", "云平台", "云服务", "云计算", "数据中心", "服务器", "数据库", "网络建设", "智慧城市", "智慧政务", "数字化", "信息化", "APP开发", "小程序", "系统集成", "运维服务", "IT服务", "人工智能", "AI", "大数据", "区块链"]),

    # === 3. 弱电安防 - 安防/监控/门禁/对讲/报警 ===
    ("弱电安防",   ["视频监控", "监控系统", "监控摄像头", "门禁系统", "智能门禁", "电子围栏", "防盗报警", "周界防范", "对讲系统", "可视对讲", "巡更系统", "停车场系统", "停车管理系统", "安检设备", "安防设备", "安全防范", "综合布线", "弱电工程", "弱电系统", "智能安防"]),

    # === 4. 通讯电子 - 通信/电子设备/芯片 ===
    ("通讯电子",   ["通信设备", "通信工程", "5G建设", "5G基站", "4G基站", "通信基站", "光纤通信", "光纤光缆", "光缆线路", "电子设备", "电子产品", "电子元器件", "芯片", "集成电路", "电路板", "雷达设备", "卫星通信", "交换机", "路由器", "智能手机", "通信运营"]),

    # === 5. 办公文教 - 学校/教学设备/办公用品 ===
    ("办公文教",   ["学校", "教学", "校园", "学生", "教师", "教材", "课桌椅", "课桌", "黑板", "图书室", "阅览室", "图书采购", "文具", "办公用品", "办公家具", "办公设备", "会议系统", "复印机", "打印机", "电脑桌", "文件柜", "多媒体教室", "录播教室", "校园网", "实验室", "实训室", "学生宿舍", "学生公寓", "高校", "大学", "中学", "小学", "幼儿园", "教育局", "学徒培训", "科院", "研究院", "图书馆", "博物馆"]),

    # === 6. 交通运输 - 车辆/道路/桥梁/船舶 ===
    ("交通运输",   ["汽车采购", "汽车租赁", "客车", "公交车", "校车", "货车", "运输车辆", "运输服务", "物流服务", "客运服务", "货运", "码头", "港口", "航道", "船舶", "轮船", "轨道交通", "地铁", "轻轨", "车站", "高铁", "铁路工程", "信号系统", "车辆维修", "车辆保养", "交通设施", "公交站", "出租车", "网约车"]),

    # === 7. 能源化工 - 电力/煤炭/石化/天然气 ===
    ("能源化工",   ["变电站", "输电线路", "配电", "供电工程", "电力工程", "电网建设", "光伏发电", "光伏", "风电", "风力发电", "新能源", "充电桩", "充电站", "煤炭", "煤化工", "石油化工", "石化", "天然气", "燃气工程", "加油站", "储能", "输变电", "电力设备", "电池", "蓄电池"]),

    # === 8. 水利水电 - 水电站/水利/水库 ===
    # 移除 "渠道" (78 误匹配, "销售渠道"/"营销渠道" 等)
    ("水利水电",   ["水电站", "水电工程", "水利工程", "水库", "水厂", "蓄水", "堤防", "河道治理", "水闸", "泵站", "灌溉", "水土保持", "引水工程", "调水工程", "水文站", "防汛物资", "防汛工程", "水利枢纽", "堤坝", "闸门", "排涝", "农田水利"]),

    # === 9. 市政基建 - 道路/桥梁/管网/城市基础设施 ===
    # 扩充: 农村公路/公路安防工程
    ("市政基建",   ["市政道路", "道路工程", "道路建设", "道路施工", "桥梁工程", "桥梁建设", "隧道工程", "管网工程", "给排水", "供水工程", "排水工程", "燃气管道", "热力管道", "供暖工程", "路灯工程", "井盖", "路面", "沥青", "路基", "公路工程", "农村公路", "公路安全", "生命防护", "城市绿化", "园林绿化", "广场建设", "公园建设", "管道工程", "管网改造", "市政工程", "市政建设", "市政设施", "环卫设施", "公交站亭", "户外广告"]),

    # === 10. 工程建筑 - 房屋建筑/土建 ===
    ("工程建筑",   ["建筑工程", "房屋建筑", "建筑施工", "建筑安装", "土建工程", "土建施工", "砌筑", "混凝土", "钢筋工程", "脚手架", "主体施工", "装饰工程", "装修工程", "幕墙工程", "钢结构", "厂房建设", "仓库建设", "教学楼建设", "宿舍楼建设", "办公楼建设", "住宅楼", "地基", "桩基", "建筑装饰", "建筑材料采购", "建筑工程项目"]),

    # === 11. 农林牧渔 - 农业/林业/畜牧/渔业 (避免匹配"农业银行") ===
    # 扩充: 造林/种草/绿化种植/土地流转等
    ("农林牧渔",   ["农场", "种植", "种植业", "养殖", "养殖业", "畜牧业", "牧草", "畜棚", "家禽", "家畜", "饲料", "兽药", "兽医", "林业", "森林防火", "苗圃", "苗木", "花卉种植", "园林", "渔业", "水库养鱼", "农药", "化肥采购", "种子采购", "农作物", "果蔬", "蔬菜大棚", "养殖塘", "猪场", "鸡场", "牛场", "粮食收购", "粮食储备", "棉麻", "造林", "种草", "草地", "草原", "退耕还林", "还林", "还草", "公益林", "经济林", "果林", "茶园", "茶园建设", "生猪", "肉牛", "奶牛", "羊养殖", "肉鸡", "蛋鸡", "水产养殖", "海洋牧场", "远洋渔业", "淡水养殖", "捕捞", "种苗", "育苗", "栽植", "管护", "林下经济", "高标准农田", "农田水利"]),

    # === 12. 环保绿化 - 环保/环卫/污水处理/生态修复 ===
    # 扩充: 排放权/排污权/生态保护/水土保持等
    ("环保绿化",   ["污水处理", "污水治理", "垃圾处理", "垃圾焚烧", "垃圾清运", "环卫", "环卫车辆", "清扫车", "洒水车", "保洁服务", "废气治理", "脱硫", "脱硝", "除尘设备", "土壤修复", "污染治理", "环境监测", "环保设备", "环境工程", "绿化养护", "绿化种植", "绿化苗木", "园林养护", "除尘", "净化设备", "排放权", "排污权", "排污许可", "减排", "碳排放", "碳交易", "生态保护", "生态修复", "水土保持", "水土流失", "矿山修复", "采煤沉陷", "湿地保护", "湿地修复", "自然保护区", "水源保护", "水源地保护", "空气治理", "扬尘治理", "噪声治理", "固废处理", "危废处理", "医废处理", "餐厨垃圾", "污泥处理", "烟气治理", "挥发性有机物", "COD", "氨氮", "总磷", "环保管家", "环境监理", "环境咨询", "环境评估"]),

    # === 13. 食品饮品 - 食品/食材/食堂 ===
    ("食品饮品",   ["食品采购", "食材采购", "粮油采购", "米面采购", "蔬菜采购", "水果采购", "肉类采购", "水产采购", "乳制品", "饮料采购", "酒采购", "茶叶采购", "食堂承包", "食堂食材", "食堂餐饮", "厨房设备", "餐具", "消毒柜", "炊事设备", "食品加工"]),

    # === 14. 通讯电子(优先) / 仪器仪表 ===
    ("仪器仪表",   ["仪器", "仪表", "测量仪器", "检测仪器", "分析仪器", "实验仪器", "光学仪器", "电子仪器", "计量器具", "校准设备", "检定设备", "测试设备", "传感器", "示波器", "光谱仪", "色谱仪"]),

    # === 15. 机械设备 - 电梯/起重/机床/工程机械 ===
    # 扩充: 电梯/扶梯/电梯维保
    ("机械设备",   ["电梯采购", "电梯安装", "电梯维保", "扶梯", "自动扶梯", "升降梯", "机床", "数控机床", "起重机", "塔吊", "叉车", "挖掘机", "装载机", "推土机", "压路机", "搅拌机", "卷扬机", "输送机", "风机", "水泵", "阀门采购", "锅炉", "压力容器", "起重设备", "设备维修", "设备保养", "工业机械", "机械设备", "机械加工", "电梯更新", "电梯改造", "电梯大修", "电梯更换", "电梯安全", "电梯检验"]),

    # === 16. 材料配件 - 原材料/五金/电缆 ===
    ("材料配件",   ["钢材采购", "水泥采购", "沙子采购", "石料采购", "木料采购", "砖块采购", "焊条", "管材采购", "电线电缆采购", "开关插座", "五金配件", "零部件", "原材料采购", "建材采购", "金属材料"]),

    # === 17. 家居建材 - 家具/装饰/卫浴/灯具/陶瓷砖 ===
    # 扩充: 陶瓷砖(地砖/墙砖)/防水卷材
    ("家居建材",   ["家具采购", "床采购", "床垫采购", "沙发采购", "衣柜采购", "餐桌采购", "橱柜", "瓷砖采购", "地板采购", "门窗采购", "卫浴", "马桶", "浴室柜", "花洒", "灯具", "灯饰", "家居", "家居用品", "家居装饰", "陶瓷砖", "地砖", "墙砖", "瓷砖", "洁具", "卫浴采购", "防水卷材", "建筑陶瓷"]),

    # === 18. 服装布料 - 服装/纺织/床上用品/PPE ===
    # 扩充: 被装/被罩/床单/窗帘/地毯/制式服装/工作鞋/口罩/棉纱/劳保用品
    ("服装布料",   ["服装采购", "制服采购", "工作服采购", "校服采购", "被服采购", "床品采购", "床上用品", "被装", "被褥", "被罩", "床单", "床罩", "枕套", "枕芯", "窗帘", "地毯", "毛毯", "毛巾被", "面料", "布料", "棉纺", "纺织", "印染", "缝制", "劳保服装", "防护服", "工服", "标志服", "制式服装", "制式被服", "皮鞋", "胶鞋", "雨靴", "防护靴", "工作鞋", "校鞋", "布鞋", "雨衣", "工作帽", "安全帽", "手套", "劳保手套", "口罩", "防护口罩", "棉纱", "棉布", "毛纺", "丝绸", "布艺", "床上用品采购", "窗帘采购", "地毯采购", "工作服", "防护服采购", "被服", "床品", "服装"]),

    # === 19. 服务采购 - 通用服务/咨询/物业/保险 ===
    # 移除 "招标代理" (212 误匹配, 每篇政府采购公告都有"招标代理")
    # 移除 "代理服务" (138 误匹配, "代理服务机构" 通用)
    ("服务采购",   ["保险服务", "保险采购", "咨询服务", "审计服务", "评估服务", "维护服务", "维修服务", "保养服务", "物业服务", "保洁服务", "保安服务", "餐饮服务", "运输服务", "印刷服务", "广告服务", "设计服务", "监理服务", "造价咨询", "工程咨询", "财务咨询", "法律咨询", "人力资源", "劳务派遣", "测量服务", "检测服务", "检测报告", "评估报告", "认证服务", "认证咨询", "培训服务", "培训课程", "考试服务", "保安", "物业管理", "物业", "维修保养", "年保", "运营服务", "运营管理", "运营维护", "劳务", "保安服务", "食堂服务", "餐饮管理", "物业服务", "物业服务采购", "物业服务项目"]),

    # === 20. 制造生成 - 制造/生产/加工 ===
    # 移除 "生产" (180 误匹配, "生产厂家"/"生产日期" 等)
    # 移除 "加工厂" 等过于具体的词
    ("制造生成",   ["制造", "加工", "生产设备采购", "生产线建设", "工厂建设", "厂房", "生产车间", "装配", "机加工", "制造设备", "生产线", "生产设备", "加工设备", "装配线", "加工中心", "制造工艺", "生产工艺", "加工工艺", "生产制造", "加工制造", "制造生产线"]),

    # === 21. 日用百货 - 日用品/清洁用品/洗涤/餐具 ===
    # 扩充: 牙膏/牙刷/香皂/洗发水/洗衣液/卫生纸/拖把/扫帚/菜刀/砧板/保温杯
    # 注意: 单独 "陶瓷" 容易匹配 陶瓷砖(家居建材)/陶瓷洁具, 这里只保留 陶瓷餐具/陶瓷茶具 等明确生活用品
    ("日用百货",   ["百货采购", "日用品采购", "洗漱用品", "纸品采购", "清洁用品采购", "洗涤用品", "纸巾采购", "毛巾采购", "垃圾桶采购", "塑料制品", "玻璃制品", "日化用品", "百货", "日用品", "纸巾", "毛巾", "垃圾桶", "牙膏", "牙刷", "香皂", "肥皂", "洗发水", "沐浴露", "洗衣液", "洗衣粉", "洗洁精", "拖把", "扫帚", "簸箕", "雨伞", "晾衣架", "脸盆", "水桶", "暖瓶", "保温杯", "水杯", "陶瓷餐具", "陶瓷茶具", "保鲜膜", "保鲜袋", "垃圾袋", "卫生纸", "湿巾", "抹布", "钢丝球", "碗", "勺子", "筷子", "菜刀", "砧板", "案板", "蒸锅", "超市", "便利店", "商场", "日化", "日杂", "劳保用品", "清洁工具", "洗护用品", "厨房用品", "生活用品", "杯具", "餐具采购", "日用百货", "百货商店", "商场采购", "日用杂品", "日杂用品", "通用百货", "小百货", "劳保日用"]),

    # === 22. 债券发行 - 债券/金融/股权 ===
    # 移除 "银行" (167 误匹配, "中国银行" 在每篇政府公告几乎都出现)
    # 移除 "资金" (229 误匹配, "项目资金" 通用)
    # 移除 "金融" (102 误匹配, "金融服务" 通用)
    # 移除 "融资" (51 误匹配, "项目融资" 通用)
    # 移除 "保险" (66 误匹配, 已在 服务采购 优先, 债券发行不应再兜底)
    # 保留: 严格金融/证券/基金术语
    ("债券发行",   ["债券发行", "债券承销", "票据发行", "证券", "证券发行", "股权", "股权融资", "股权交易", "信托", "信托计划", "国库", "国库券", "主权", "主权基金", "基金", "基金发行", "基金募集", "基金托管", "定向增发", "上市保荐", "资产证券化", "IPO", "增发", "配股"]),

    # === 23. 政府部门 - 政府机关(放在最后兜底) ===
    # 扩充: 土地出让/建设用地/挂牌出让 (政府土地拍卖)
    ("政府部门",   ["政府", "机关", "消防", "公安", "警察", "交警", "税务", "财政局", "审计局", "民政局", "人社局", "卫健委", "教育局", "体育局", "文旅局", "应急管理局", "市场监督", "城管", "执法", "司法", "检察", "法院", "档案局", "档案馆", "纪念馆", "博物馆", "图书馆", "文化馆", "广播电视", "电视台", "广播电台", "党校", "街道办", "社区", "居委会", "村委会", "政务服务", "服务中心", "管理局", "国有建设用地", "土地出让", "土地交易", "土地拍卖", "土地挂牌", "建设用地", "地块", "出让公告", "挂牌出让", "招拍挂", "土地一级开发", "土地收储", "土地储备", "棚改", "旧改", "城改"]),
]


def _preprocess_classify_text(text):
    """预处理用于分类的文本: 去除 URL / HTML 标签 / 数字编号等噪音.

    目的: 减少误分类 (例如 URL 中的 "120" / "20211208" 触发 医疗卫生 的 "120" 关键词).
    """
    if not text:
        return ""
    import re
    # 1. 去除 URL
    text = re.sub(r"https?://[^\s\"'<>]+", " ", text)
    # 2. 去除 HTML 标签
    text = re.sub(r"<[^>]+>", " ", text)
    # 3. 去除冗长数字 (项目编号/合同号/电话/坐标/宽度等)
    #    保留 1-3 位的纯数字, 因为可能跟行业关键词相关 (如 5G, 4G)
    text = re.sub(r"\b\d{4,}\b", " ", text)
    # 4. 去除 px/em 等 HTML/CSS 单位
    text = re.sub(r"\b\d+px\b", " ", text, flags=re.IGNORECASE)
    # 5. 压缩空白
    text = re.sub(r"\s+", " ", text).strip()
    return text


def classify_industry(title, content="", verbose=False, log_file=None):
    """根据 title + content 关键词自动分类行业.

    返回 enums.INDUSTRY_VALUES 中的一个值. 都不匹配返回 '其他'.

    关键设计:
    1. 优先匹配 title (更短更精确)
    2. title 未命中再匹配 content (允许更宽松的关键词)
    3. 按 _INDUSTRY_RULES 顺序匹配 (前面的优先, 解决"医院建筑工程" 模糊问题)
    4. 多关键词 OR 关系, 任一匹配即生效
    5. 预处理: 去除 URL / HTML 标签 / 数字编号等噪音, 减少误分类

    Args:
        title: 标题
        content: 内容
        verbose: 是否打印/记录匹配详情
        log_file: verbose=True 时, 匹配详情追加写入该文件 (用于回填验证)

    Returns:
        str: 行业分类值

    Examples:
        >>> classify_industry("XX医院采购医疗设备", "")
        '医疗卫生'
        >>> classify_industry("龙岗区教育局2026-2027学年公办学校大宗食材采购", "")
        '办公文教'  # 关键词 学校
        >>> classify_industry("北京大学人民医院试剂采购", "")
        '医疗卫生'  # 关键词 医院

    日志格式 (verbose=True 时):
        [HIT] <id> | <industry> | <keyword> | <title>
    """
    if not title and not content:
        return "其他"
    # 1. 预处理: 去除 URL/HTML/数字等噪音
    clean_title = _preprocess_classify_text(title or "")
    clean_content = _preprocess_classify_text(content or "")

    hit = None  # (industry, keyword, source)
    # 2. 优先 title 匹配 (title 更短更精确, 避免 content 中的"120"等误匹配)
    if clean_title:
        for industry, keywords in _INDUSTRY_RULES:
            for kw in keywords:
                if kw in clean_title:
                    hit = (industry, kw, "title")
                    break
            if hit:
                break

    # 3. title 未命中, 再匹配 content
    if not hit and clean_content:
        for industry, keywords in _INDUSTRY_RULES:
            for kw in keywords:
                if kw in clean_content:
                    hit = (industry, kw, "content")
                    break
            if hit:
                break

    if hit:
        if verbose:
            import logging
            msg = f"[HIT] industry={hit[0]:8s} kw={hit[1]!r:18s} src={hit[2]:7s} title={(title or '')[:60]!r}"
            print(msg)
            if log_file:
                with open(log_file, "a", encoding="utf-8") as f:
                    f.write(msg + "\n")
        return hit[0]
    return "其他"


def clean_content(soup_or_element):
    """清理 HTML 元素: 移除脚本/样式/图片, 保留文本和表格结构.

    Word 文档转 HTML 的常见噪声 (新增清理):
    - <style> 块 (Word 模板样式, @font-face/@list/@page 等)
    - 元素 style="" 属性 (mso-* 命名空间, Word 段落样式)
    - class="Mso*" 属性
    - xml namespace 属性 (xmlns:o, xmlns:w, xmlns:dt)
    """
    from bs4 import BeautifulSoup, Tag
    element = soup_or_element

    # 1. 移除脚本/样式/图片/iframe 等噪声标签
    for tag in element.find_all(["script", "style", "img", "iframe", "embed", "object"]):
        tag.decompose()

    # 2. 移除 XML 命名空间和 Mso* 类名 (Word 文档特征)
    _NOISE_ATTRS = ["class", "style", "lang", "xml:lang", "xmlns",
                    "xmlns:o", "xmlns:w", "xmlns:dt", "xmlns:v"]
    # 单独处理 xmlns 家族 (BeautifulSoup 把它们当 attr 处理)
    for tag in element.find_all(True):
        for attr in list(tag.attrs.keys()):
            attr_lower = str(attr).lower()
            # 移除 Mso* class, style 属性, xmlns 命名空间
            if (attr_lower.startswith("xmlns") or
                    attr_lower in _NOISE_ATTRS or
                    attr_lower.startswith("data-")):
                del tag.attrs[attr]
            # 移除危险属性
            elif attr_lower in ("onclick", "onload", "onerror", "onmouseover", "onmouseout"):
                del tag.attrs[attr]
        # 移除 javascript: 链接
        if tag.get("href") and str(tag.get("href")).lower().startswith("javascript:"):
            if "href" in tag.attrs:
                del tag.attrs["href"]

    # 返回清理后的 HTML
    html = element.decode()
    # 关键: 解码 HTML 实体 (如 &nbsp; → 空格, &amp;nbsp; → 空格), 防止前端展示为字面量
    html = _decode_html_entities(html)
    # 清理元信息片段 + 空方括号
    html = _strip_junk_meta(html)
    # 移除多余空白
    html = re.sub(r"\n\s*\n", "\n", html)
    return html.strip()


# 匹配任何 HTML 标签 (<...>) 和 HTML 实体 (&xxx;)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_ENTITY_RE = re.compile(r"&[a-zA-Z]+;|&#\d+;")


def clean_title(title):
    """从标题中剥离 HTML 标签和实体, 提取纯文本

    Examples:
        >>> clean_title('<body><div><b>招标公告</b></div></body>')
        '招标公告'
        >>> clean_title('<span class="x">第一章 招标</span> ')
        '第一章 招标'
        >>> clean_title('正常标题')
        '正常标题'
    """
    if not title:
        return title

    s = str(title)

    # 用 BeautifulSoup 解析 (最稳, 处理嵌套/属性)
    try:
        from bs4 import BeautifulSoup
        s = BeautifulSoup(s, "lxml").get_text(separator="", strip=True)
    except Exception:
        # 退化: regex 强剥
        s = _HTML_TAG_RE.sub("", s)
        s = _HTML_ENTITY_RE.sub("", s)

    # 压缩空白
    s = re.sub(r"\s+", " ", s).strip()

    return s if s else title


def _normalize_title_for_dedup(title):
    """标题标准化 (用于跨 channel/跨 URL 的重复检测)

    - 剥 HTML 标签 + 解 HTML 实体
    - 全角括号 → 半角, 全角空格 → 半角
    - 压缩连续空白
    - 去首尾空白

    输入: '安阳市行政事业单位国有资产（147期）&nbsp;'
    输出: '安阳市行政事业单位国有资产(147期)'
    """
    if not title:
        return ""
    s = str(title)
    # 解 HTML 实体
    s = _decode_html_entities(s)
    # 剥 HTML 标签
    s = _HTML_TAG_RE.sub("", s)
    # 全角 → 半角 (括号/空格)
    s = s.replace("（", "(").replace("）", ")")
    s = s.replace("【", "[").replace("】", "]")
    s = s.replace("　", " ")  # 全角空格
    # 统一引号
    s = s.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    # 压缩空白
    s = re.sub(r"\s+", " ", s).strip()
    return s


def has_html_in_title(title):
    """检查标题是否仍含有 HTML 标签/实体 (未被正确清理)"""
    if not title:
        return False
    s = str(title)
    return bool(_HTML_TAG_RE.search(s) or _HTML_ENTITY_RE.search(s))


BID_INFO_FIELDS = [
    "source", "title", "url", "buyer", "buyer_contact", "agent",
    "agent_contact", "deadline", "budget", "publish_date",
    "bidding_method", "notice_nature", "bid_type", "bid_phase", "category",
    "open_bid_time", "province", "city", "project_number", "content", "transaction_result",
    "url_hash", "parent_id",
    "winner", "win_amount", "winner_contact", "industry", "buyer_type", "doc_get_time",
    "buyer_address", "agent_address", "max_price",
]

BID_SECTION_FIELDS = [
    "bid_id", "section_name", "section_number", "package_number",
    "bid_document", "estimated_price", "section_category",
    "bidding_category", "qualification", "section_content",
]

BID_ATTACHMENT_FIELDS = [
    "bid_id", "file_name", "original_url", "local_path",
    "file_size", "file_type",
]


class BaseSpider(ABC):
    def __init__(self, name):
        self.name = name
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        self.stop_check = None
        # 当前正在使用的代理 (用于失败时 mark_failed)
        self._current_proxy = None
        # 是否对本采集器启用代理 (由 PROXY_SPIDERS 白名单控制; 留空=全部启用)
        spider_key = _spider_key_from_class(type(self))
        self._use_proxy = PROXY_SPIDER_SET is None or spider_key in PROXY_SPIDER_SET
        self.spider_key = spider_key
        # 记录本采集器代理使用统计
        self._proxy_success = 0
        self._proxy_fail = 0

    def _should_stop(self):
        if self.stop_check and self.stop_check():
            return True
        return False

    def _get_proxies(self, force_new=False) -> dict:
        """获取本请求要使用的代理 (如果启用)

        force_new=True: 失败重试时强制换新IP, 等待时间更长 (最多15s)
        """
        try:
            from bid_collector.utils.proxy import proxy_rotator
            if not proxy_rotator.is_enabled() or not self._use_proxy:
                return {}
            # 重试时等待更长时间, 确保拿到新IP而非直连
            wait_timeout = 15.0 if force_new else 8.0
            p = proxy_rotator.get_proxy(force_new=force_new, wait_timeout=wait_timeout)
            if p:
                self._current_proxy = p
                return {"http": p.url, "https": p.url}
        except Exception as e:
            logger.debug(f"[{self.name}] 获取代理失败: {e}")
        self._current_proxy = None
        return {}

    def _mark_proxy_success(self):
        try:
            from bid_collector.utils.proxy import proxy_rotator
            if self._current_proxy:
                proxy_rotator.mark_success(self._current_proxy)
                self._proxy_success += 1
        except Exception:
            pass
        finally:
            self._current_proxy = None

    def _mark_proxy_failed(self):
        try:
            from bid_collector.utils.proxy import proxy_rotator
            if self._current_proxy:
                proxy_rotator.mark_failed(self._current_proxy)
                self._proxy_fail += 1
        except Exception:
            pass
        finally:
            self._current_proxy = None

    @abstractmethod
    def fetch_list(self, page=1, **kwargs):
        pass

    @abstractmethod
    def fetch_detail(self, url):
        pass

    @abstractmethod
    def parse_list(self, html):
        pass

    @abstractmethod
    def parse_detail(self, html, url):
        pass

    def request(self, url, method="GET", params=None, data=None, json=None, encoding=None, verify=True, force_new_proxy=False, raw_response=False):
        """统一请求方法, 失败时自动换IP重试 (若启用代理)"""
        from urllib.parse import urlparse
        from bid_collector.config import REFERERS
        parsed = urlparse(url)
        domain = parsed.netloc
        referer = REFERERS.get(domain, f"https://{domain}/")

        last_err = None
        for attempt in range(MAX_RETRIES):
            if self._should_stop():
                return None
            proxies = {}
            sess = None
            try:
                # 重试时强制换新IP (attempt > 0 或外部指定 force_new_proxy)
                proxies = self._get_proxies(force_new=(attempt > 0 or force_new_proxy))
                # 用代理时, 每次都创建独立 session 避免 cookie/连接池指纹
                if proxies:
                    sess = requests.Session()
                    sess.headers.update(HEADERS)
                    sess.headers["Referer"] = referer
                else:
                    sess = self.session
                    if "Referer" not in sess.headers:
                        sess.headers["Referer"] = referer

                kwargs = dict(params=params, timeout=REQUEST_TIMEOUT, verify=verify)
                if proxies:
                    kwargs["proxies"] = proxies
                if json is not None:
                    kwargs["json"] = json
                elif data is not None:
                    kwargs["data"] = data
                if method == "GET":
                    resp = sess.get(url, **kwargs)
                else:
                    resp = sess.post(url, **kwargs)

                if not raw_response:
                    if encoding:
                        resp.encoding = encoding
                    else:
                        resp.encoding = resp.apparent_encoding

                # 遇到限流/被封的状态码: 标记代理失败并换新IP重试
                if resp.status_code in (400, 403, 429, 502, 503):
                    logger.warning(f"[{self.name}] HTTP {resp.status_code} (疑似被封/限流), 换IP重试: {url[:80]}")
                    self._mark_proxy_failed()
                    if attempt < MAX_RETRIES - 1:
                        time.sleep(REQUEST_DELAY * (attempt + 1) * 2)  # 限流时翻倍延迟
                    continue

                resp.raise_for_status()
                self._mark_proxy_success()
                return resp if raw_response else resp.text
            except requests.RequestException as e:
                last_err = e
                logger.warning(
                    f"[{self.name}] 请求失败(第{attempt + 1}次): {url[:80]}, 错误: {type(e).__name__}: {str(e)[:120]}"
                )
                self._mark_proxy_failed()
                if attempt < MAX_RETRIES - 1:
                    time.sleep(REQUEST_DELAY * (attempt + 1))
            finally:
                # 关闭代理专用 session 防止连接/内存泄漏
                # (self.session 是共享的, 不能关闭)
                if proxies and sess is not None and sess is not self.session:
                    try:
                        sess.close()
                    except Exception:
                        pass
        if last_err:
            logger.error(f"[{self.name}] 请求最终失败: {url[:80]}, 最后错误: {last_err}")
        return None

    @staticmethod
    def compute_url_hash(url):
        return hashlib.sha256(url.encode("utf-8")).hexdigest()

    def save_bid(self, bid_data):
        url_hash = self.compute_url_hash(bid_data["url"])
        existing = db_manager.query_one(
            "SELECT id FROM bid_info WHERE url_hash = %s", (url_hash,)
        )
        if existing:
            logger.debug(f"[{self.name}] 跳过已存在 (url_hash): {bid_data['title'][:30]}")
            return False

        # 二次去重: 同一公告可能因多分类/多渠道用不同 URL 入库
        # (如 ggzy.gov.cn 同一公告同时出现在 政府采购 b41000/ 和 工程建设 b42000/)
        # 标准化 title (去空白/HTML 实体/全半角), 再按 title + source 查
        raw_title = bid_data.get("title", "")
        source_val = bid_data.get("source", self.name)
        try:
            norm_title = _normalize_title_for_dedup(raw_title)
            if norm_title and len(norm_title) > 6:
                # 用标准化后的 title 去查 (因为入库时也用 norm_title 回填)
                existing2 = db_manager.query_one(
                    "SELECT id FROM bid_info WHERE title = %s AND source = %s LIMIT 1",
                    (norm_title, source_val)
                )
                if existing2:
                    logger.info(f"[{self.name}] 跳过已存在 (title 重复): {raw_title[:30]}")
                    return False
                # 回填标准化后的 title → 确保下次进来精确匹配有效
                bid_data["title"] = norm_title
        except Exception:
            pass  # 二次去重失败不阻塞主流程

        title = bid_data.get("title", "")
        if "国土成交" in title:
            logger.info(f"[{self.name}] 跳过国土成交类型: {title[:30]}")
            return False

        # 最后一道防线: 强制清理 title 中的 HTML (防止采集器未清理)
        if has_html_in_title(title):
            cleaned = clean_title(title)
            if cleaned and 4 <= len(cleaned) <= 200:
                logger.debug(f"[{self.name}] title 含HTML, 已清理: {title[:50]} -> {cleaned[:50]}")
                title = cleaned
                bid_data["title"] = title
            else:
                logger.info(f"[{self.name}] title 含HTML且清理后无效, 跳过: {title[:50]}")
                return False

        bid_data["url_hash"] = url_hash
        if "source" not in bid_data:
            bid_data["source"] = self.name

        # 最后一道防线: 统一解码 content / sections 中的 HTML 实体
        # (如 &nbsp; &amp; &quot; &#39; 等), 防止入库后前端展示为字面量
        # 各爬虫 list 阶段可能直接取 API 字段, 不一定都走 clean_content
        try:
            if bid_data.get("content"):
                bid_data["content"] = _decode_html_entities(bid_data["content"])
                bid_data["content"] = _strip_junk_meta(bid_data["content"])
            for sec in bid_data.get("sections") or []:
                if sec.get("section_content"):
                    sec["section_content"] = _decode_html_entities(sec["section_content"])
                    sec["section_content"] = _strip_junk_meta(sec["section_content"])
                if sec.get("section_name"):
                    sec["section_name"] = _decode_html_entities(sec["section_name"])
        except Exception as e:
            logger.debug(f"[{self.name}] 解码 HTML 实体失败 (忽略): {e}")

        bid_result_data = bid_data.pop("bid_result", None)

        for field in BID_INFO_FIELDS:
            if field not in bid_data:
                bid_data[field] = None

        # 标准化 bid_type (公告类型) / category (采购分类) / notice_nature (公告性质)
        # 防止历史数据/不同 spider 不一致:
        # - bid_type 限定为标准公告类型 (招标公告/中标候选人公示/...)
        # - category 固定为 4 个值之一 (工程类/服务类/货物类/其他)
        # - notice_nature 固定为 4 个值之一 (正常公告/变更公告/澄清公告/更正公告)
        try:
            from bid_collector.spiders.bid_type_helper import set_bid_type_category
            # 传入 spider 已显式设置的 bid_phase, 避免从 bid_type 反向推断覆盖
            # (符合项目约束: bid_phase 需由爬虫显式设置)
            set_bid_type_category(bid_data, bid_phase=bid_data.get("bid_phase"))
        except Exception as e:
            logger.debug(f"[{self.name}] 标准化 bid_type/category/notice_nature 失败: {e}")

        # 兜底: 投标开始时间(开标时间) 通常 = 投标截止时间
        # 业务规则: 如果正文未单独披露开标时间, 则开标时间 = 投标截止时间
        # 对所有爬虫统一生效, 避免开标时间字段空白
        try:
            deadline_val = bid_data.get("deadline")
            open_bid_val = bid_data.get("open_bid_time")
            if deadline_val and not open_bid_val:
                bid_data["open_bid_time"] = deadline_val
                logger.debug(
                    f"[{self.name}] 开标时间兜底=截止时间: {deadline_val!r} (项目: {title[:30]})"
                )
        except Exception as e:
            logger.debug(f"[{self.name}] 开标时间兜底失败 (忽略): {e}")

        # 兜底: 反向规则 - 若开标时间有值但截止时间为空, 则截止时间 = 开标时间
        # 业务规则: 公告中只披露一个时间时, 默认该时间同时是截止时间与开标时间
        try:
            deadline_val = bid_data.get("deadline")
            open_bid_val = bid_data.get("open_bid_time")
            if open_bid_val and not deadline_val:
                bid_data["deadline"] = open_bid_val
                logger.debug(
                    f"[{self.name}] 截止时间兜底=开标时间: {open_bid_val!r} (项目: {title[:30]})"
                )
        except Exception as e:
            logger.debug(f"[{self.name}] 截止时间兜底失败 (忽略): {e}")

        # 兜底: 项目编号常常出现在标题中 (如 "xxx项目（项目编号：JXCXR2026-JC-012）竞争性磋商")
        # 如果正文未提取到, 尝试从标题中正则匹配
        # 覆盖所有爬虫, 防止字段空白
        try:
            if not bid_data.get("project_number"):
                title_text = bid_data.get("title", "") or ""
                pn = _extract_project_number_from_title(title_text)
                if pn:
                    bid_data["project_number"] = pn[:100]
                    logger.debug(
                        f"[{self.name}] 项目编号兜底=标题: {pn!r} (项目: {title[:30]})"
                    )
        except Exception as e:
            logger.debug(f"[{self.name}] 项目编号兜底失败 (忽略): {e}")

        # 兜底: 采购单位 (buyer) 从标题提取
        # 适用于企业自主招标等正文无"招标人:"标准字段的场景
        # 注意: 某些爬虫 (如 guangdong) 标题为项目名, 误提取率高, 可通过
        # _skip_buyer_title_fallback=True 禁用此兜底
        try:
            if not bid_data.get("buyer") and not getattr(self, "_skip_buyer_title_fallback", False):
                title_text = bid_data.get("title", "") or ""
                by = _extract_buyer_from_title(title_text)
                if by:
                    bid_data["buyer"] = by[:200]
                    logger.debug(
                        f"[{self.name}] 采购单位兜底=标题: {by!r} (项目: {title[:30]})"
                    )
        except Exception as e:
            logger.debug(f"[{self.name}] 采购单位兜底失败 (忽略): {e}")

        # 兜底: 行业分类 (industry) 根据 title + content 关键词自动分类
        # 适用于所有爬虫, 保证 industry 字段填充率
        try:
            if not bid_data.get("industry"):
                title_text = bid_data.get("title", "") or ""
                content_text = bid_data.get("content", "") or ""
                ind = classify_industry(title_text, content_text)
                if ind:
                    bid_data["industry"] = ind
                    logger.debug(
                        f"[{self.name}] 行业分类兜底: {ind!r} (项目: {title[:30]})"
                    )
            else:
                from bid_collector.db.enums import INDUSTRY_SET
                current_ind = bid_data["industry"]
                if current_ind not in INDUSTRY_SET:
                    title_text = bid_data.get("title", "") or ""
                    content_text = bid_data.get("content", "") or ""
                    ind = classify_industry(title_text, content_text)
                    logger.warning(
                        f"[{self.name}] 行业值 '{current_ind!r}' 不在允许列表中, 已替换为 '{ind}' (项目: {title[:30]})"
                    )
                    bid_data["industry"] = ind
        except Exception as e:
            logger.debug(f"[{self.name}] 行业分类兜底失败 (忽略): {e}")

        # 自动分类 (工程类/服务类/货物类/其他) - 仅当 category 标准化后仍为"其他"时, 尝试用 AI 分类器细化
        if not bid_data.get("category") or bid_data.get("category") == "其他":
            try:
                from bid_collector.utils.classifier import classify_bid_category
                bid_data["category"] = classify_bid_category(
                    title=bid_data.get("title", ""),
                    content=bid_data.get("content", ""),
                    bid_type=bid_data.get("bid_type", ""),
                    industry=bid_data.get("industry", ""),
                    buyer_type=bid_data.get("buyer_type", ""),
                )
            except Exception as e:
                logger.debug(f"[{self.name}] 分类失败, 设为'其他': {e}")
                bid_data["category"] = "其他"

        # 金额字段统一为 '万元' 格式 (110万元 / 0.54万元 / 0.55555万元)
        try:
            from bid_collector.utils.extractor import format_budget_wan
            for money_field in ("budget", "max_price", "win_amount"):
                val = bid_data.get(money_field)
                if val:
                    formatted = format_budget_wan(val)
                    if formatted and formatted != val:
                        logger.debug(f"[{self.name}] {money_field}: {val!r} -> {formatted!r}")
                        bid_data[money_field] = formatted
        except Exception as e:
            logger.debug(f"[{self.name}] 金额归一化失败: {e}")

        # 同项目关联 (parent_id): 用于广东等多阶段项目
        #   同一 projectCode 的多个公告, 首个入库作为 root, 后续节点的 parent_id 指向 root
        #   跨阶段 (招标计划→资格预审→招标公告→...→中标结果) 共享项目根
        try:
            if not bid_data.get("parent_id"):
                project_number = bid_data.get("project_number", "") or ""
                if project_number:
                    parent_id = self._resolve_parent_id(project_number, source=bid_data.get("source"))
                    if parent_id:
                        bid_data["parent_id"] = parent_id
                        logger.debug(
                            f"[{self.name}] 关联项目 root: project_number={project_number!r}, parent_id={parent_id} (项目: {title[:30]})"
                        )
        except Exception as e:
            logger.debug(f"[{self.name}] parent_id 关联失败 (忽略): {e}")

        sql_params = {f: bid_data.get(f) for f in BID_INFO_FIELDS}
        placeholders = ", ".join([f"%({f})s" for f in BID_INFO_FIELDS])
        fields_str = ", ".join([f"`{f}`" for f in BID_INFO_FIELDS])
        sql = f"INSERT INTO bid_info ({fields_str}) VALUES ({placeholders})"
        bid_id = db_manager.execute(sql, sql_params)

        sections = bid_data.get("sections", [])
        if sections and bid_id:
            self._save_sections(bid_id, sections)

        attachments = bid_data.get("attachments", [])
        if attachments and bid_id:
            self._save_attachments(bid_id, attachments)

        logger.info(f"[{self.name}] 保存成功: {bid_data['title'][:50]}")

        if bid_result_data and bid_id:
            self._save_bid_result(bid_id, bid_data, bid_result_data)

        # 异步触发 DeepSeek 补全采购单位/中标单位概况
        if bid_id:
            try:
                from bid_collector.spiders.profile_enricher import enrich_bid_record
                enrich_bid_record(bid_id, async_mode=True)
            except Exception as e:
                logger.debug(f"[{self.name}] 触发 DeepSeek 补全失败 (忽略): {e}")

        return True

    def _save_bid_result(self, parent_id, parent_data, bid_result_data):
        result_content = bid_result_data.get("content", "")
        result_title = bid_result_data.get("title", "") or parent_data.get("title", "")
        result_url = bid_result_data.get("url", "") or parent_data.get("url", "")

        if not result_content:
            return

        # 解码 HTML 实体 (如 &nbsp;), 防止前端展示为字面量
        result_content = _decode_html_entities(result_content)
        result_title = re.sub(r'<[^>]+>', '', result_title).strip()

        result_bid = {
            "source": parent_data.get("source"),
            "title": result_title if result_title else parent_data.get("title", ""),
            "url": result_url,
            "buyer": parent_data.get("buyer"),
            "buyer_contact": parent_data.get("buyer_contact"),
            "agent": parent_data.get("agent"),
            "agent_contact": parent_data.get("agent_contact"),
            "deadline": parent_data.get("deadline"),
            "budget": parent_data.get("budget"),
            "publish_date": parent_data.get("publish_date"),
            "bidding_method": parent_data.get("bidding_method"),
            "notice_nature": "已开标",
            "bid_type": "交易结果",
            "open_bid_time": parent_data.get("open_bid_time"),
            "province": parent_data.get("province"),
            "city": parent_data.get("city"),
            "content": result_content,
            "transaction_result": None,
            "url_hash": self.compute_url_hash(result_url + "#result"),
            "parent_id": parent_id,
        }

        extracted = self._extract_bid_result_info(result_content)
        result_bid.update(extracted)

        for field in BID_INFO_FIELDS:
            if field not in result_bid:
                result_bid[field] = None

        sql_params = {f: result_bid.get(f) for f in BID_INFO_FIELDS}
        placeholders = ", ".join([f"%({f})s" for f in BID_INFO_FIELDS])
        fields_str = ", ".join([f"`{f}`" for f in BID_INFO_FIELDS])
        sql = f"INSERT INTO bid_info ({fields_str}) VALUES ({placeholders})"
        result_bid_id = db_manager.execute(sql, sql_params)

        if result_bid_id:
            result_attachments = bid_result_data.get("attachments", [])
            if result_attachments:
                self._save_attachments(result_bid_id, result_attachments)
            logger.info(f"[{self.name}] 保存中标公告: {result_bid['title'][:50]}")

    def _extract_bid_result_info(self, text):
        result = {}
        if not text:
            return result

        winner = None
        win_amount = None

        # 方法1：从表格中提取中标候选人（如"投标人名称"列）
        lines = text.split('\n')
        in_candidate_table = False
        for line in lines:
            line = line.strip()
            if '投标人名称' in line and '|' in line:
                in_candidate_table = True
                continue
            if in_candidate_table and '|' in line:
                cells = [c.strip() for c in line.split('|') if c.strip()]
                if len(cells) >= 2 and cells[1] and not cells[1].startswith('标段'):
                    if '公司' in cells[1] or '集团' in cells[1] or '有限' in cells[1]:
                        if not winner:
                            winner = cells[1]
                        if len(cells) >= 3 and not win_amount:
                            am = re.search(r'([\d,]+\.?\d*)', cells[2])
                            if am:
                                win_amount = am.group(1) + '元'
                        in_candidate_table = False
                        break
            elif in_candidate_table and not line:
                continue
            elif in_candidate_table and '【' in line:
                in_candidate_table = False

        # 方法2：从纯文本中提取
        if not winner:
            m = re.search(r"(?:第一中标候选人|中标候选人)[：:]*\s*([^\s,，。；;\n（(（]+(?:公司|集团|有限|部|院|所|处|中心)[^\s,，。；;\n）)）]*)", text)
            if m:
                winner = m.group(1).strip()

        if not winner:
            m = re.search(r"(?:中标|成交)(?:候选人|供应商|单位|人)[名称]*[：:]\s*([^\s,，。；;\n（(（]+(?:公司|集团|有限|部|院|所|处|中心)[^\s,，。；;\n）)）]*)", text)
            if m:
                winner = m.group(1).strip()

        if not winner:
            m = re.search(r"([^\s,，。；;\n（(（]+(?:公司|集团|有限))[^\s,，。；;\n]*为(?:第一)?(?:中标|成交)(?:候选人|供应商|单位|人)", text)
            if m:
                winner = m.group(1).strip()

        if winner:
            winner = re.sub(r"(为中标人|为成交供应商|为中标供应商|为中标候选人)$", "", winner)
            result["winner"] = winner

        if not win_amount:
            m = re.search(r"(?:中标|成交).{0,4}(?:金额|价格|报价)[：:]*\s*\n?\s*([\d,]+\.?\d*\s*万?元?)", text)
            if m:
                win_amount = m.group(1).strip()

        if win_amount:
            result["win_amount"] = win_amount

        return result

    def _save_sections(self, bid_id, sections):
        clean_sections = []
        for section in sections:
            section["bid_id"] = bid_id
            for field in BID_SECTION_FIELDS:
                if field not in section:
                    section[field] = None
            clean_sections.append({f: section.get(f) for f in BID_SECTION_FIELDS})

        placeholders = ", ".join([f"%({f})s" for f in BID_SECTION_FIELDS])
        fields_str = ", ".join([f"`{f}`" for f in BID_SECTION_FIELDS])
        sql = f"INSERT INTO bid_section ({fields_str}) VALUES ({placeholders})"
        try:
            db_manager.execute_many(sql, clean_sections)
            logger.debug(f"[{self.name}] 保存 {len(sections)} 个标段")
        except Exception as e:
            logger.error(f"[{self.name}] 保存标段失败: {e}")

    def _resolve_parent_id(self, project_number, source=None):
        """根据项目编号查找同项目的首个入库节点作为 parent_id.

        业务场景 (广东等多阶段项目):
        - 同一 projectCode 有 7~9 个不同阶段的公告
        - 首个入库的公告作为 root (parent_id=NULL), 后续节点 parent_id → root.id
        - 阶段 (按 noticeThirdType 排序): 招标计划 → 资格预审 → 招标公告 → 招标文件 → 投标文件
                                      → 评标报告 → 中标候选人公示 → 中标结果 → 合同公告
        - 入库顺序与发布顺序大致一致, 但不保证, 首个入库即可

        返回: root.id (int) 或 None
        """
        if not project_number:
            return None
        try:
            # 性能优化 (重要):
            #   1. 使用复合索引 idx_proj_src_parent (project_number, source, parent_id)
            #   2. 用 id ASC 替代 publish_date ASC (id 是主键, 索引叶子节点有序, 无 filesort)
            #   3. id ASC + LIMIT 1 = 入库最早的, 与 publish_date ASC 等价
            # 性能: 1000 次查询 ≈ 0.82ms/次, 5000 次导入约 4.1s
            if source:
                sql = (
                    "SELECT id FROM bid_info "
                    "WHERE project_number = %s AND source = %s AND parent_id IS NULL "
                    "ORDER BY id ASC LIMIT 1"
                )
                row = db_manager.query_one(sql, (project_number, source))
            else:
                sql = (
                    "SELECT id FROM bid_info "
                    "WHERE project_number = %s AND parent_id IS NULL "
                    "ORDER BY id ASC LIMIT 1"
                )
                row = db_manager.query_one(sql, (project_number,))
            if row:
                return row["id"]
            return None
        except Exception as e:
            logger.debug(f"[{self.name}] _resolve_parent_id 失败: {e}")
            return None

    def download_attachment(self, original_url, bid_id, file_name):
        """预下载指定域名的附件，返回 (相对路径, 文件大小)；失败时保留原链接由前端兜底。"""
        from urllib.parse import urlparse
        import uuid

        host = (urlparse(original_url).hostname or "").lower()
        if not ATTACHMENT_DOWNLOAD_ENABLED or host not in ATTACHMENT_DOWNLOAD_DOMAINS:
            return None, None

        resp = self.request(original_url, raw_response=True)
        if resp is None:
            return None, None
        content = resp.content or b""
        if not content:
            logger.warning(f"[{self.name}] 附件内容为空: {original_url}")
            return None, None
        if len(content) > ATTACHMENT_DOWNLOAD_MAX_BYTES:
            logger.warning(f"[{self.name}] 附件超过大小限制，未保存: {file_name}, {len(content)}B")
            return None, None
        # 防止原站返回 HTML 错误页却被保存成 PDF/ZIP
        prefix = content[:1024].lstrip().lower()
        if prefix.startswith(b"<") and (b"<html" in prefix or b"<body" in prefix):
            logger.warning(f"[{self.name}] 附件响应为 HTML 错误页，未保存: {original_url}")
            return None, None

        ext = os.path.splitext(file_name)[1].lower()
        if ext not in ATTACHMENT_EXTENSIONS:
            ext = ".bin"
        relative_path = f"ccgp/{bid_id}/{uuid.uuid4().hex}{ext}"
        absolute_path = os.path.join(ATTACHMENT_DIR, *relative_path.split("/"))
        os.makedirs(os.path.dirname(absolute_path), exist_ok=True)
        temp_path = absolute_path + ".download"
        try:
            with open(temp_path, "wb") as f:
                f.write(content)
            os.replace(temp_path, absolute_path)
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        logger.info(f"[{self.name}] 附件预下载成功: {file_name}, {len(content)}B, {relative_path}")
        return relative_path, len(content)

    def _save_attachments(self, bid_id, attachments):
        """保存附件记录；政采网等指定域名先预下载，成功后写入 local_path。"""
        if not attachments:
            return
        saved_count = 0
        for att in attachments:
            original_url = att.get("url", "")
            file_name = att.get("name", "")
            if not original_url:
                continue
            if not file_name:
                file_name = original_url.split("/")[-1].split("?")[0] or "link"

            ext = os.path.splitext(file_name)[1].lower()
            if ext and ext not in ATTACHMENT_EXTENSIONS:
                continue
            file_type = ext.lstrip(".") if ext else None
            local_path = None
            local_path, file_size = self.download_attachment(original_url, bid_id, file_name)

            att_data = {
                "bid_id": bid_id,
                "file_name": file_name,
                "original_url": original_url,
                "local_path": local_path,
                "file_size": file_size,
                "file_type": file_type,
            }
            for field in BID_ATTACHMENT_FIELDS:
                if field not in att_data:
                    att_data[field] = None
            placeholders = ", ".join([f"%({f})s" for f in BID_ATTACHMENT_FIELDS])
            fields_str = ", ".join([f"`{f}`" for f in BID_ATTACHMENT_FIELDS])
            sql = f"INSERT INTO bid_attachment ({fields_str}) VALUES ({placeholders})"
            try:
                db_manager.execute(sql, att_data)
                saved_count += 1
            except Exception as e:
                if local_path:
                    try:
                        os.remove(os.path.join(ATTACHMENT_DIR, *local_path.split("/")))
                    except OSError:
                        pass
                logger.error(f"[{self.name}] 保存附件记录失败: {file_name}, 错误: {e}")
        if saved_count:
            logger.debug(f"[{self.name}] 保存 {saved_count} 个附件链接")

    def _should_skip_item(self, item, detail_text=None):
        """统一过滤: 返回 (skip: bool, reason: str)
        过滤规则:
        1. 发布时间 > 今天 (未来的标讯, 显然是脏数据)
        2. 标题是 "1"/纯数字/空/太短
        3. 标题包含测试/占位关键词
        4. 内容空/太短/是占位文字
        """
        from datetime import datetime, date
        title = (item.get("title") or "").strip()
        title_l = title.lower()

        # 1. 标题过滤
        if not title:
            return True, "标题为空"
        # 含 HTML 标签/实体 (未被清理)
        if has_html_in_title(title):
            return True, f"标题含HTML标签: {title[:50]}"
        if title in ("1", "2", "3", "4", "5", "6", "7", "8", "9", "0"):
            return True, f"标题是占位数字 ({title})"
        if title.isdigit():
            return True, f"标题是纯数字 ({title})"
        if len(title) < 5:
            return True, f"标题过短 ({len(title)} 字符): {title}"
        # 测试/占位关键词
        bad_words = ("test", "测试", "ceshi", "占位", "placeholder", "样例", "demo", "示例", "暂无")
        for w in bad_words:
            if w in title_l:
                return True, f"标题含测试/占位词 ({w}): {title[:30]}"
        # 重复字符 (如 "。。。。。" "------")
        if len(set(title)) <= 2 and len(title) >= 6:
            return True, f"标题是重复字符: {title[:30]}"

        # 2. 发布时间过滤 (未来的日期)
        pub = item.get("publish_date") or item.get("pub_date") or item.get("notice_pub_date")
        if pub:
            pub_str = str(pub).strip()
            pub_date = None
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
                try:
                    pub_date = datetime.strptime(pub_str[:19], fmt).date()
                    break
                except (ValueError, TypeError):
                    continue
            if pub_date:
                today = date.today()
                if pub_date > today:
                    return True, f"发布时间在未来 ({pub_date} > 今天 {today}): {title[:30]}"

        # 3. 内容过滤 (如果有 detail_text)
        if detail_text is not None:
            content = (detail_text or "").strip()
            if not content:
                return True, f"内容为空: {title[:30]}"
            if len(content) < 30:
                return True, f"内容过短 ({len(content)} 字符): {title[:30]} - {content[:30]}"
            # 占位文字
            placeholder_words = ("暂无内容", "暂无数据", "正在加载", "占位符", "敬请期待", "内容加载中", "无内容")
            if any(w in content for w in placeholder_words) and len(content) < 100:
                return True, f"内容是占位文字: {content[:30]}"

        return False, ""

    def _filter_by_date(self, items, start_date):
        """按 start_date 后过滤 (供自定义 run() 的子类调用, 作为安全网).

        Args:
            items: parse_list 返回的 list[dict], 每条含 publish_date/date/pub_date
            start_date: 'YYYY-MM-DD' 字符串 或 datetime.date
        Returns:
            过滤后的 list (只保留发布日期 >= start_date 的项)
        """
        from datetime import datetime as _dt, date as _date
        if not start_date or not items:
            return items
        if isinstance(start_date, _date):
            cutoff = start_date
        else:
            try:
                cutoff = _dt.strptime(str(start_date)[:10], "%Y-%m-%d").date()
            except (ValueError, TypeError):
                return items
        kept = []
        for it in items:
            pub = it.get("publish_date") or it.get("date") or it.get("pub_date")
            if not pub:
                kept.append(it)
                continue
            pub_str = str(pub).strip()[:10]
            try:
                pub_d = _dt.strptime(pub_str, "%Y-%m-%d").date()
            except (ValueError, TypeError):
                kept.append(it)
                continue
            if pub_d >= cutoff:
                kept.append(it)
        return kept

    def run(self, max_pages=5, start_date=None, **kwargs):
        """统一采集入口.

        Args:
            max_pages: 最多采集多少页
            start_date: 起始日期 (str 'YYYY-MM-DD' 或 datetime.date), 早于此日期的公告跳过
                        None 表示不限制. 各 spider 会尝试传给 API; 此外 base 层
                        也会在 parse_list 之后做 post-filter 作为兜底.
        """
        from datetime import date as _date, datetime as _dt
        cutoff_date = None
        if start_date:
            if isinstance(start_date, _date):
                cutoff_date = start_date
            else:
                try:
                    cutoff_date = _dt.strptime(str(start_date)[:10], "%Y-%m-%d").date()
                except (ValueError, TypeError):
                    logger.warning(f"[{self.name}] start_date 格式无效: {start_date!r}, 忽略")
                    cutoff_date = None
        cutoff_str = cutoff_date.isoformat() if cutoff_date else "-"
        logger.info(f"[{self.name}] 开始采集, 最大页数: {max_pages}, 起始日期: {cutoff_str}")
        total_saved = 0
        rate_limited_count = [0]  # 用列表实现 nonlocal
        for page in range(1, max_pages + 1):
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号, 中断采集")
                break

            logger.info(f"[{self.name}] 正在采集第 {page} 页...")
            html = self.fetch_list(page=page, start_date=cutoff_date, **kwargs)
            if not html:
                logger.warning(f"[{self.name}] 第 {page} 页获取失败, 跳过")
                continue

            items = self.parse_list(html)
            # 限流标记
            if isinstance(items, dict) and items.get("__rate_limited__"):
                code = items.get("code")
                msg = items.get("message")
                rate_limited_count[0] += 1
                if rate_limited_count[0] >= 3:
                    logger.error(f"[{self.name}] 已连续 {rate_limited_count[0]} 次被限流 (code={code}), 停止本轮采集: {msg}")
                    break
                # 退避策略: 30s, 60s, 120s
                from bid_collector.config import RATE_LIMIT_RETRY_DELAYS
                wait_sec = RATE_LIMIT_RETRY_DELAYS[min(rate_limited_count[0] - 1, len(RATE_LIMIT_RETRY_DELAYS) - 1)]
                logger.warning(f"[{self.name}] API 限流 (code={code}), 等待 {wait_sec}s 后重试第 {page} 页...")
                if self._should_stop():
                    break
                time.sleep(wait_sec)
                page -= 1  # 重试这一页
                continue
            rate_limited_count[0] = 0  # 成功一次就重置

            # 翻页间隔: 某些平台反爬严格 (如 ggzy.gov.cn), 需每页之间 sleep
            page_interval = kwargs.get("_page_interval", 0)
            if page_interval and page > 1:
                time.sleep(page_interval)

            # 日期后过滤 (兜底, 防止 API 层不支持 start_date)
            if cutoff_date and items:
                from datetime import datetime as _dt2, timedelta as _td
                kept, dropped = [], 0
                earliest_seen = None
                for it in items:
                    pub = it.get("publish_date") or it.get("date") or it.get("pub_date")
                    if not pub:
                        kept.append(it)
                        continue
                    pub_str = str(pub).strip()[:10]
                    try:
                        pub_d = _dt2.strptime(pub_str, "%Y-%m-%d").date()
                    except (ValueError, TypeError):
                        logger.debug(f"[{self.name}] 日期解析失败, 保留: {pub!r}")
                        kept.append(it)
                        continue
                    if earliest_seen is None or pub_d < earliest_seen:
                        earliest_seen = pub_d
                    if pub_d < cutoff_date:
                        dropped += 1
                    else:
                        kept.append(it)
                if dropped:
                    logger.info(f"[{self.name}] 第 {page} 页日期过滤: 丢弃 {dropped} 条 (< {cutoff_str})")
                items = kept
                if earliest_seen and earliest_seen < cutoff_date and not kept:
                    logger.info(f"[{self.name}] 第 {page} 页已全部早于 {cutoff_str}, 提前结束")
                    break
                elif earliest_seen and earliest_seen < cutoff_date and kept:
                    logger.info(f"[{self.name}] 第 {page} 页部分早于 {cutoff_str}, 继续采集")

            if not items:
                logger.info(f"[{self.name}] 第 {page} 页无数据, 停止采集")
                break

            for item in items:
                if self._should_stop():
                    logger.info(f"[{self.name}] 收到停止信号, 中断采集")
                    break

                item_title = item.get("title", "")
                # 1. 过滤: 国土成交类型 (旧规则保留)
                if "国土成交" in item_title:
                    logger.info(f"[{self.name}] 跳过国土成交类型: {item_title[:30]}")
                    continue
                # 2. 过滤: 标题/日期脏数据 (新规则, 在拉详情前先过滤)
                skip, reason = self._should_skip_item(item)
                if skip:
                    logger.info(f"[{self.name}] 过滤跳过: {reason}")
                    continue
                try:
                    detail_html = self.fetch_detail(item["url"])
                    if detail_html:
                        detail = self.parse_detail(detail_html, item["url"])
                        records = detail.get("_records", [])
                        if not records:
                            detail_content = detail.get("content", "")
                            # 3. 过滤: 内容脏数据 (拉到详情后再过滤一次)
                            skip2, reason2 = self._should_skip_item(item, detail_text=detail_content)
                            if skip2:
                                logger.info(f"[{self.name}] 过滤跳过: {reason2}")
                                continue
                            item.update(detail)
                            if self.save_bid(item):
                                total_saved += 1
                        else:
                            for record in records:
                                if self._should_stop():
                                    break
                                merged = dict(item)
                                merged.update(record)
                                if "title" not in record or not record["title"]:
                                    merged["title"] = item.get("title", "")
                                # 过滤 (应用到 merged 后)
                                rec_text = merged.get("content", "") or merged.get("description", "")
                                skip3, reason3 = self._should_skip_item(merged, detail_text=rec_text)
                                if skip3:
                                    logger.info(f"[{self.name}] 过滤跳过: {reason3}")
                                    continue
                                if self.save_bid(merged):
                                    total_saved += 1
                    time.sleep(REQUEST_DELAY)
                except Exception as e:
                    logger.error(f"[{self.name}] 处理失败: {item.get('title', '')[:30]}, 错误: {e}")

            if self._should_stop():
                break

            time.sleep(REQUEST_DELAY)

        logger.info(f"[{self.name}] 采集完成, 共保存 {total_saved} 条")
        return total_saved
