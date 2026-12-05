from unittest import TestCase

from eval.check_alert_rules import examples
from src.verify.alert_rules import evaluate, load_policy, AMOUNT, FORECAST, STATUS


class AlertRuleTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = examples()

    def setUp(self):
        self.policy = load_policy()
        self.watch = {v["公司"] for v in self.f.values()}

    def decide(self, kind, a, b, **changes):
        return evaluate(kind,self.f[a],dict(self.f[b], **changes),self.watch,self.policy)

    def test_status_changes(self):
        for a,b,level in [("Z501","Z502","关注"),("Z502","Z503","优先复核")]:
            self.assertEqual(self.decide(STATUS,a,b)["级别"],level)
        self.assertEqual(self.decide(STATUS,"Z502","Z503",阶段="暂缓")["结果"],"忽略")
        self.assertEqual(self.decide(STATUS,"Z501","Z503",阶段="拟终止")["结果"],"忽略")

    def test_amount_and_custom_policy(self):
        result=self.decide(AMOUNT,"T73","T74")
        self.assertEqual((result["中点或单值变化"], result["变动百分比"], result["公司影响"]),
                         ("-30","-4.08","待评估"))
        self.assertEqual(result["级别"], "关注")
        self.policy["规则"][AMOUNT]["升级变动百分比"]="4"
        self.assertEqual(self.decide(AMOUNT,"T73","T74")["级别"],"优先复核")
        self.policy["规则"][AMOUNT]["启用"]=False
        self.assertEqual(self.decide(AMOUNT,"T73","T74")["结果"],"忽略")

    def test_scope_evidence_and_dates(self):
        for changes in [dict(来源性质="报道"),dict(事项="另一合同"),dict(引文=""),
                        dict(归属已确认=False),dict(材料="T73"),dict(区间="12"),
                        dict(公司="澄浦公司"),dict(披露时间="2026-01-01 00:00")]:
            with self.subTest(changes=changes):
                self.assertEqual(self.decide(AMOUNT,"T73","T74",**changes)["结果"],"待核")
        self.watch.clear()
        self.assertEqual(self.decide(AMOUNT,"T73","T74")["结果"],"忽略")

    def test_unit_and_boundary(self):
        self.assertEqual(self.decide(AMOUNT,"T73","T74",区间=["7350000"]*2,单位="元")["结果"],"忽略")
        self.assertEqual(self.decide(AMOUNT,"T73","T74",区间=["661.5"]*2)["级别"],"优先复核")
        self.assertEqual(self.decide(AMOUNT,"T73","T74",单位="美元")["结果"],"待核")

    def test_earnings(self):
        result=self.decide(FORECAST,"P01","P02")
        self.assertEqual((result["下限变化"],result["上限变化"],result["变动百分比"]),("-180","-300","-26.67"))
        for changes in [dict(报告期="2024年度"),dict(指标="扣非净利润"),dict(区间=["700","620"])]:
            self.assertEqual(self.decide(FORECAST,"P01","P02",**changes)["结果"],"待核")
        self.assertEqual(self.decide(FORECAST,"P01","P02",阶段="实际")["结果"],"忽略")

    def test_zero_and_negative_forecast(self):
        old=dict(self.f["P01"],区间=["-100","100"])
        new=dict(self.f["P02"],区间=["-80","90"])
        r=evaluate(FORECAST,old,new,self.watch,self.policy)
        self.assertEqual((r["结果"],r["变动百分比"]),("提醒",None))
        old["区间"]=["-300","-100"]
        self.assertEqual(evaluate(FORECAST,old,new,self.watch,self.policy)["变动百分比"],"102.50")
