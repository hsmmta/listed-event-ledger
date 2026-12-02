"""工作台时间口径和批次边界。接收回看依据首次新增的系统批次。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Replay:
    clock: str = "public"
    batch: int = 0
    side: str = "after"
    minute: str = ""

    @classmethod
    def parse(cls, db, params):
        clock = params.get("clock", ["public"])[0]
        side = params.get("side", ["after"])[0]
        raw = params.get("batch", [""])[0]
        if clock not in ("public", "received") or side not in ("before", "after"):
            raise ValueError("无效回看口径")
        if not raw:
            return cls(clock=clock)
        number = int(raw)
        if not 0 < number < 2**63:
            raise ValueError("无效批次")
        row = db.execute("SELECT received FROM intake_batches WHERE id=?", (number,)).fetchone()
        if not row:
            raise ValueError("批次不存在")
        return cls(clock, number, side, row[0][:16])

    def params(self):
        result = {"clock": self.clock} if self.clock != "public" else {}
        if self.batch:
            result.update(batch=self.batch, side=self.side)
        return result

    def cutoff(self, until):
        return min(until or self.minute, self.minute) if self.batch else until

    @property
    def title(self):
        label = "系统已收到" if self.clock == "received" else "当时已公开"
        if self.batch:
            label += f" · 批次 {self.batch} " + ("入库前" if self.side == "before" else "入库后")
        return label
