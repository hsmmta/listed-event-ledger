"""窄口径解析明确报告期、归母净利润及金额的业绩披露。"""
from decimal import Decimal
import re

from src.link.resolve import SENTENCE


PERIOD = re.compile(r"(20\d{2})年(年度|度|半年度|第一季度|一季度|第三季度|前三季度)")
METRIC = r"(?:归母净利润|归属于上市公司股东的净利润)"
VALUE = r"([+-]?\d+(?:\.\d+)?)\s*"
UNIT = r"(亿元|万元|元)"
FIGURE = re.compile(METRIC + r"(?:预计)?(?:为|约为|为约)?\s*" + VALUE + UNIT
                    + r"?(?:\s*(?:至|到|~|～)\s*" + VALUE + UNIT + r")?(?=[。；，\n]|$)")
DISCLOSURE = re.compile(r"业绩预告|年度报告|季度报告|年报披露|实际披露")


# 两份已核版式的文字层。用紧凑文本识别跨行表头，同时保留到原文字层的字符映射。
TABLE_TITLE = re.compile(
    r"证券代码：(?P<code>[0-9]{6})证券简称：[^：]{1,20}公告编号：(?P<notice>[0-9]{4}-[0-9]{3})"
    r"(?P<company>[一-龥]{2,48}股份有限公司)(?P<year>20[0-9]{2})年度业绩预告(?P<revision>修正公告)?"
    r"一、本期业绩预计情况"
)
MONEY = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
CURRENT_LOSS = (r"(?P<quote>归属于上市公司股东的净利润亏损：(?P<small>" + MONEY
                + r")万元[–~～至](?P<large>" + MONEY + r")万元)")


def extract_pdf_forecast(source, body, page_map):
    positions = [i for i, char in enumerate(body) if not char.isspace()]
    compact = "".join(body[i] for i in positions)
    header = TABLE_TITLE.match(compact)
    if not header or (header["code"], header["notice"]) not in {
        ("300152", "2025-002"), ("300152", "2025-008")
    }:
        return None
    result = {"事件类型": "业绩", "公司": "", "报告期": "", "指标": "归母净利润", "项目": "",
              "对手": "", "材料性质": "未核", "引述来源": "", "说法": [], "金额": [],
              "待复核": ["PDF表头、披露主体、报告期或本期归母净利润行待核"], "业绩值": None}
    if source != header["company"] + "公告":
        return result
    year = header["year"]
    period = year + "年度"
    result.update(公司=header["company"], 报告期=period, 项目=period + "归母净利润", 材料性质="公告披露")
    if compact.count(f"（一）业绩预告期间{year}年1月1日—{year}年12月31日") != 1:
        return result
    revised = bool(header["revision"])
    section = "（三）修正后业绩预告情况：" if revised else "（二）业绩预告情况"
    columns = "项目本报告期上年同期" + ("是否进行修正" if revised else "")
    # 匹配完整表头和下一行边界，排除前次预告的引述、同期列、扣非及营收。
    pattern = (section + "1.√预计净利润为负值；" + columns + CURRENT_LOSS +
               "亏损：" + MONEY + "万元" + ("是" if revised else "") + "扣除非经常性损")
    rows = list(re.finditer(pattern, compact))
    if len(rows) != 1:
        return result
    row, = rows
    small, large = [Decimal(row[k].replace(",", "")) for k in ("small", "large")]
    if small > large:
        return result
    start = positions[row.start("quote")]
    end = positions[row.end("quote") - 1] + 1
    stage = "修正" if revised else "预告"
    claim = dict(动作=stage, 原句=body[start:end], 起点=start, 终点=end)
    if isinstance(page_map, list):
        pages = [span["页码"] for span in page_map if isinstance(span, dict)
                 and type(span.get("页码")) is int and type(span.get("起点")) is int
                 and type(span.get("终点")) is int and span["起点"] <= start < end <= span["终点"]]
        if len(pages) == 1:
            claim["页码"] = pages[0]
    result.update(待复核=[], 说法=[claim],
                  业绩值=dict(阶段=stage, 下限=str(-large), 上限=str(-small), 单位="万元"))
    return result


def extract_earnings(source, body, page_map=None):
    if body.startswith("证券代码："):
        table = extract_pdf_forecast(source, body, page_map)
        if table is not None:
            return table
    if not (re.search(METRIC, body) and DISCLOSURE.search(body)):
        return None
    company = source[:-2] if source.endswith("公司公告") else ""
    periods = {year + "年" + {"一季度": "第一季度", "年度": "度"}.get(term, term)
               for year, term in PERIOD.findall(body)}
    period = next(iter(periods)) if len(periods) == 1 else ""
    result = {"事件类型": "业绩", "公司": company, "报告期": period, "指标": "归母净利润",
              "项目": period + "归母净利润", "对手": "", "材料性质": "公告披露" if company else "报道",
              "引述来源": "", "说法": [], "金额": [], "待复核": [], "业绩值": None}
    revision = re.search(r"业绩预告[（(]?修正|修正(?:后)?(?:的)?业绩预告", body)
    forecast = "预告" in body or "预计" in body
    actual = re.search(r"年度报告|季度报告|年报披露|实际披露", body)
    stage = "修正" if revision else ("预告" if forecast else "实际")
    matches = list(FIGURE.finditer(body))
    if (not company or not period or len(matches) != 1 or (forecast and actual)
            or re.search(r"同比|扣非|扣除非经常性损益|亏损|尚未|撤回|未确认|未披露|不实|有误|拟披露", body)):
        result["待复核"].append("发布主体、报告期、指标口径或数值适用范围待核")
        return result
    match = matches[0]
    low, unit1, high, unit2 = match.groups()
    unit = unit2 or unit1
    if (not unit or (unit1 and unit2 and unit1 != unit2) or
            (high and (stage == "实际" or Decimal(low) > Decimal(high)))):
        result["待复核"].append("金额单位、区间或披露阶段待核")
        return result
    sentence = next(s for s in SENTENCE.finditer(body) if s.start() <= match.start() < s.end())
    result["说法"] = [{"动作": stage, "原句": sentence.group(), "起点": sentence.start(), "终点": sentence.end()}]
    result["业绩值"] = {"阶段": stage, "下限": low, "上限": high or low, "单位": unit}
    return result
