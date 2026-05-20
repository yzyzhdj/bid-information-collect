import re

test_data = '''临沂市河东区郑旺镇大官庄还建项目(一期)临沂市河东区郑旺镇大官庄还建项目（一期）
发布时间：2027-10-18 11:03
信息来源：
临沂市公共资源电子交易系统
原文链接地址
临沂市河东区郑旺镇大官庄还建项目（一期）资格预审公告
一、招标条件
临沂市河东区郑旺镇大官庄还建项目（一期）已经有关部门批准建设，按照《中华人民共和国招标投标法》、《中华人民共和国招标投标法实施
条例》、《电子招投标办法》等法律法规的规定，现对临沂市河东区郑旺镇大官庄还建项目（一期）进行公开招标，择优选定施工单位。      
二、项目概况与招标范围
1
、工程概况：
临沂市河东区郑旺镇大官庄还建项目（一期），
项目位于临沂市河东区郑旺镇大官庄，建筑面积约1.30万平方米，总投资约3400万元。主要建设内容为郑旺镇大官庄还建项目1-5#住宅楼及相应
室内配套。包含设计施工图范围内的建筑、装饰、安装、管网、景观绿化、道路等工程
（具体招标内容详见施工图纸及工程量清单）。
2
、
标段划分：共划分为一个标段
3
、计划工期：360天。具体开工日期以招标人通知为准，各投标人可暂按要求天数编制施工组织设计。
4
、质量要求：
工程质量符合国家施工及验收规范规定的合格标准。
5
、资金来源：自筹资金。
三、投标人资格要求
1
、申请人须同时具备建设行政主管部门核发的建筑工程施工总承包叁级及以上资质，具有有效的安全生产许可证，具备独立法人资格，且在人员
、设备、资金等方面具备相应的施工能力。'''

lines = test_data.split('\n')

# 先做一个预处理：把被换行打断的数字标题合并
merged_lines = []
# 状态：0=正常，1=刚看到数字，2=刚看到数字+标点
state = 0
buffer = ''
for line in lines:
    trimmed = line.strip()
    if state == 0:
        # 正常状态
        if re.match(r'^\d+$', trimmed):
            # 看到单独的数字，进入状态1
            buffer = trimmed
            state = 1
        else:
            merged_lines.append(line)
    elif state == 1:
        # 刚看到数字
        if re.match(r'^[.、]', trimmed):
            # 接下来是标点，合并，进入状态2
            buffer += trimmed
            state = 2
        elif trimmed:
            # 不是标点，把buffer和当前行都输出
            merged_lines.append(buffer)
            merged_lines.append(line)
            buffer = ''
            state = 0
        else:
            # 空行，保持状态，暂存
            merged_lines.append(line)
    elif state == 2:
        # 刚看到数字+标点
        if trimmed:
            # 有内容，合并，输出，回到状态0
            merged_lines.append(buffer + trimmed)
            buffer = ''
            state = 0
        else:
            # 空行，保持状态，暂存
            merged_lines.append(line)
# 处理剩余内容
if state > 0:
    merged_lines.append(buffer)

print("预处理后的行：")
for i, line in enumerate(merged_lines):
    print(f"{i:2d}: {repr(line)}")
