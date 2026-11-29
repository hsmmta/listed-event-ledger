"""工作台简报和研究工具共用的单份材料披露摘要。"""
def judgment(row):
    actions = list(dict.fromkeys(c["动作"] for c in row["说法"]))
    value = row.get("业绩值")
    if value:
        bounds = list(dict.fromkeys([value["下限"], value["上限"]]))
        return value["阶段"] + " " + " 至 ".join(bounds) + value["单位"]
    result = actions or ["披露内容待核"]
    for a in row["金额"]:
        result.append(a["原文角色"] + " " + a["数值"] + a["单位"])
    task = row.get("金额复核")
    if task and not task["记录"]:
        result.append("机器抽取，金额待核")
    return "，".join(result)
