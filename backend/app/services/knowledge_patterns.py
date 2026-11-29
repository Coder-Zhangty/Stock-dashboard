"""Causal pattern rules and reproducible teaching examples for the same vocabulary."""
from dataclasses import dataclass
from statistics import mean
from typing import Callable

from app.schemas.knowledge import AnimationBar, KnowledgeCard

SINGLE = "单根 K 线"
MULTI = "组合 K 线"
STRUCTURE = "几何结构与中继"
PRICE_ACTION = "谐波与价格行为"
GAP = "缺口与量价"


@dataclass(frozen=True)
class Candle:
    o: float
    h: float
    l: float
    c: float
    v: float = 100

    @property
    def body(self):
        return abs(self.c - self.o)

    @property
    def spread(self):
        return self.h - self.l

    @property
    def upper(self):
        return self.h - max(self.o, self.c)

    @property
    def lower(self):
        return min(self.o, self.c) - self.l

    def mirror(self):
        return Candle(200 - self.o, 200 - self.l, 200 - self.h, 200 - self.c, self.v)


@dataclass(frozen=True)
class Atom:
    key: str
    zh: str
    en: str
    family: str
    direction: int
    rule: str
    story: str
    examples: tuple[Candle, ...]
    matches: Callable[[list[Candle]], bool]


def candle(opening, close, low, high):
    return Candle(opening, high, low, close)


def stick(close, opening=None, width=.5):
    opening = close - .25 if opening is None else opening
    return candle(opening, close, min(opening, close) - width, max(opening, close) + width)


def _make(family, key, zh, en, direction, rule, story, examples, matches):
    return Atom(key, zh, en, family, direction, rule, story, tuple(examples), matches)


def _mirror(atom, key, names, rule, story):
    return _make(atom.family, key, *names, -atom.direction, rule, story, [bar.mirror() for bar in atom.examples],
                 lambda bars: atom.matches([bar.mirror() for bar in bars]))


def _single(key, zh, en, direction, rule, story, example, test):
    return _make(SINGLE, key, zh, en, direction, rule, story, [example], lambda bars: bars[-1].spread > 0 and test(bars[-1]))


HAMMER = _single("hammer", "锤子线", "Hammer", 1, "下影≥2×实体，上影≤全幅的15%，实体占10%–35%。",
                 "像球碰地弹起：盘中卖方压低价格，随后买方把成交价拉回振幅上端。",
                 candle(102, 103, 99, 103.3),
                 lambda b: .1 <= b.body / b.spread <= .35 and b.lower >= 2 * b.body and b.upper <= .15 * b.spread)
MARUBOZU = _single("bull_marubozu", "光头大阳线", "Bullish Marubozu", 1, "阳线实体≥全幅的90%。",
                   "像拔河的一方从开局一直向前，另一方几乎没有推回去。",
                   candle(98, 104, 97.9, 104.15), lambda b: b.c > b.o and b.body >= .9 * b.spread)
SINGLES = (
    _single("doji", "十字星", "Doji", 0, "实体≤全幅的8%，上下影各≥全幅的25%。",
            "像一场平局：买卖双方都曾占上风，收盘又回到开盘附近。",
            candle(100, 100.1, 97, 103), lambda b: b.body <= .08 * b.spread and min(b.lower, b.upper) >= .25 * b.spread),
    HAMMER,
    _mirror(HAMMER, "shooting_star", ("流星线", "Shooting Star"), "上影≥2×实体，下影≤全幅的15%，实体占10%–35%。",
            "像冲高后被天花板挡回：追价买盘遭遇卖单，收盘回到振幅下端。"),
    _single("hanging_man", "上吊线", "Hanging Man", -1, HAMMER.rule,
            "上涨后的长下影先揭示承接曾经失灵；后续跌破而非下影本身才验证弱势。",
            HAMMER.examples[0], lambda b: HAMMER.matches([b])),
    _single("inverted_hammer", "倒锤子", "Inverted Hammer", 1, "上影≥2×实体，下影≤全幅的15%，实体占10%–35%。",
            "下跌后买盘首次向上试探；收盘退回，须靠后续突破验证。",
            HAMMER.examples[0].mirror(), lambda b: HAMMER.matches([b.mirror()])),
    MARUBOZU,
    _mirror(MARUBOZU, "bear_marubozu", ("光头大阴线", "Bearish Marubozu"), "阴线实体≥全幅的90%。",
            "像闸门被持续打开，卖压从开盘延续到收盘，盘中反抽很有限。"),
    _single("spinning_top", "纺锤线", "Spinning Top", 0, "实体占全幅12%–30%，两侧影线均不短于实体。",
            "像在两头摇摆的陀螺：价格上下试探，成交没有形成明显方向。",
            candle(99.5, 100.5, 97, 103), lambda b: .12 <= b.body / b.spread <= .3 and min(b.lower, b.upper) >= b.body),
    _single("dragonfly", "蜻蜓十字", "Dragonfly Doji", 1, "实体与上影各≤全幅的8%，下影≥全幅的80%。",
            "像从深坑爬回原地：低位卖压未能维持，收盘几乎回到最高区。",
            candle(103, 103.06, 98, 103.15), lambda b: max(b.body, b.upper) <= .08 * b.spread and b.lower >= .8 * b.spread),
    _single("gravestone", "墓碑十字", "Gravestone Doji", -1, "实体与下影各≤全幅的8%，上影≥全幅的80%。",
            "像升空后又落回跑道：更高价格一度成交，却没能守到收盘。",
            candle(98.94, 99, 98.85, 104), lambda b: max(b.body, b.lower) <= .08 * b.spread and b.upper >= .8 * b.spread),
)


def _combo(key, zh, en, side, rule, story, raw, match):
    examples = [candle(*row) for row in raw]
    return _make(MULTI, key, zh, en, side, rule, story, examples, lambda bars: match(*bars[-len(examples):]))


def up(bar):
    return bar.c > bar.o


def down(bar):
    return bar.c < bar.o


ENGULF = _combo("bull_engulfing", "看涨吞没", "Bullish Engulfing", 1,
                "前阴后阳；后开≤前收、后收≥前开；后实体≥1.3×前实体。",
                "像拔河第二局反转：后来的买方吞掉前一局卖方控制的整个实体。",
                [(102, 99, 98, 103), (98.8, 103.2, 98.4, 104)],
                lambda a, b: down(a) and up(b) and b.o <= a.c and b.c >= a.o and b.body >= 1.3 * a.body)
HARAMI = _combo("bull_harami", "看涨孕线", "Bullish Harami", 1,
                "前阴后阳；后实体严格在前实体内部且≤前实体的60%。",
                "像大浪后的小浪：卖方先取得很大幅度，随后卖压收缩，买方开始还手。",
                [(105, 98, 97, 106), (99, 102, 98.5, 102.5)],
                lambda a, b: down(a) and up(b) and a.c < b.o < b.c < a.o and b.body <= .6 * a.body)
PIERCE = _combo("piercing", "刺透形态", "Piercing Line", 1,
                "前阴后阳；后开低于前低，后收高于前实体中点且仍低于前开。",
                "买方收回了前一轮跌幅的过半，但还没有吞没整根阴线。",
                [(105, 99, 98, 106), (97.5, 103, 97, 104)],
                lambda a, b: down(a) and up(b) and b.o < a.l and (a.o + a.c) / 2 < b.c < a.o)
MORNING = _combo("morning_star", "启明星", "Morning Star", 1,
                 "首阴且实体≥首幅60%；中柱实体≤首实体35%且位于首收下方；末阳收过首实体中点。",
                 "先急跌，随后卖压停顿，最后买方收回前段跌幅的过半。",
                 [(105, 99, 98.5, 105.5), (98.6, 98.2, 97, 99), (98.5, 103, 98, 104)],
                 lambda a, b, c: down(a) and a.body >= .6 * a.spread and b.body <= .35 * a.body
                 and max(b.o, b.c) < a.c and up(c) and c.c > (a.o + a.c) / 2)
SOLDIERS = _combo("three_soldiers", "红三兵", "Three White Soldiers", 1,
                  "三根连续阳线，各实体≥全幅55%，收盘连续升高，后两根分别开在前实体内。",
                  "需求不是一次突袭：下一轮从前一实体内重新接力，连续抬高收盘。",
                  [(97, 100, 96.5, 100.5), (99, 103, 98.5, 103.5), (102, 106, 101.5, 106.5)],
                  lambda a, b, c: all(up(x) and x.body >= .55 * x.spread for x in (a, b, c))
                  and a.c < b.c < c.c and a.o <= b.o <= a.c and b.o <= c.o <= b.c)
RISING = _combo("rising_three", "上升三法", "Rising Three Methods", 1,
                "首根强阳，随后三根下行且全幅位于首根内；末根阳线收高于首根最高。",
                "趋势像爬坡时短暂歇脚；整理不破原有范围，最后才恢复扩张。",
                [(96, 103, 95, 104), (102, 101, 100, 103), (101, 99.5, 98, 102), (99.5, 98, 97, 100), (98.5, 105, 98, 106)],
                lambda a, b, c, d, e: up(a) and a.body >= .6 * a.spread and b.c > c.c > d.c
                and all(a.l <= x.l <= x.h <= a.h for x in (b, c, d)) and up(e) and e.c > a.h)
MULTIS = (ENGULF,
          _mirror(ENGULF, "bear_engulfing", ("看跌吞没", "Bearish Engulfing"), "前阳后阴；后开≥前收、后收≤前开，后实体≥1.3×前实体。",
                  "后来的卖方收回前一局买方控制的实体，原有追价者被套在区间上端。"),
          HARAMI, _mirror(HARAMI, "bear_harami", ("看跌孕线", "Bearish Harami"),
                          "前阳后阴，后实体严格在前实体内部且≤前实体的60%。", "上涨扩张后的卖盘开始还手，收盘尚未穿出母线。"),
          PIERCE, _mirror(PIERCE, "dark_cloud", ("乌云盖顶", "Dark Cloud Cover"),
                          "前阳后阴；后开高于前高，前开<后收<前实体中点。", "开盘再创高位却回落到前一波上涨的一半以下。"),
          MORNING, _mirror(MORNING, "evening_star", ("黄昏星", "Evening Star"),
                           "首阳且实体≥首幅60%；中柱小实体在首收上方；末阴收低于首实体中点。",
                           "上涨加速、犹疑停顿、随即掉头，追高买盘的防线被压低。"),
          SOLDIERS, _mirror(SOLDIERS, "three_crows", ("三只乌鸦", "Three Black Crows"),
                             "三根实体≥全幅55%的连续阴线；收盘递减，后两根开在前实体内。",
                             "卖盘在每一次反弹开盘后重新接管，逐步把收盘压低。"),
          RISING, _mirror(RISING, "falling_three", ("下降三法", "Falling Three Methods"),
                          "首根强阴，三根逐步反抽但价格仍在首根内；末阴收低于首根最低。",
                          "跌势途中短暂回补，反弹没有越出母线，卖盘再度加速。"),
          _combo("inside_bar", "内包线", "Inside Bar", 0, "后柱最高低于前高、最低高于前低；后柱全幅≤前幅70%。",
                 "像弹簧缩进更窄的盒子，方向仍需等待母线边界被突破。",
                 [(97, 103, 96, 104), (101, 100, 98.5, 102.5)],
                 lambda a, b: a.h > b.h and a.l < b.l and b.spread <= .7 * a.spread))


def _price_shape(family, key, zh, en, side, levels, criteria, rule, story):
    """Study a compressed sequence of consecutive swing landmarks plus its trigger."""
    n = len(levels)
    return _make(family, key, zh, en, side, rule, story, [stick(price) for price in levels],
                 lambda history: criteria([bar.c for bar in history[-n:]]))


def _similar(a, b, span, pct=.18):
    return abs(a - b) <= max(1e-12, span * pct)


def _double(p):
    a, b, c, d = p
    return b > max(a, c) and d > b and _similar(a, c, b - min(a, c))


def _shoulder(p):
    a, b, c, d, e, f = p
    return c < min(a, e) < max(b, d) and b > max(a, c) and d > max(c, e) \
        and _similar(a, e, max(b, d) - c) and _similar(b, d, max(b, d) - c) and f > max(b, d)


DOUBLE = _price_shape(STRUCTURE, "double_bottom", "双底", "Double Bottom", 1, [96, 102, 96.5, 104], _double,
                      "两个低点差≤形态振幅18%；中间反弹为颈线；触发收盘高于颈线。",
                      "同一低价区两次出现承接，买方最终攻过中间反弹的高度。")
HEAD = _price_shape(STRUCTURE, "head_shoulders_bottom", "头肩底", "Inverse Head and Shoulders", 1,
                    [98, 103, 94, 103.4, 98.5, 106], _shoulder,
                    "三个低点中中部最低；双肩和两侧反弹分别相差≤形态振幅18%；收盘越过较高颈点。",
                    "中部抛压创造最低价，随后卖方在右侧没再取得同样的幅度。")
TRIPLE = _price_shape(STRUCTURE, "triple_bottom", "三重底", "Triple Bottom", 1, [96, 102, 96.4, 102.5, 96.2, 104],
                      lambda p: max(p[::2]) - min(p[::2]) <= .18 * (max(p[1:4:2]) - min(p[::2]))
                      and min(p[1:4:2]) > max(p[::2]) and p[-1] > max(p[1:4:2]),
                      "三个低点差≤颈线至最低点的18%；前两次反弹均高于三低点；收盘越过两次反弹的高点。",
                      "多次试探同一底部却未下破，突破时再检验等待区间的卖压。")
BULL_FLAG = _price_shape(STRUCTURE, "bull_flag", "上升旗形", "Bull Flag", 1, [94, 106, 102, 104, 100, 105],
                         lambda p: p[1] - p[0] >= 1.7 * (p[1] - p[4]) > 0
                         and p[1] > p[3] > p[2] > p[4] and p[5] > p[3],
                         "旗杆涨幅≥旗面回撤的1.7倍；回撤高、低点递减；收盘越过旗面右侧高点。",
                         "急涨后获利盘缓慢回吐，若回撤在旗杆以内，出口仍可向上。")

STRUCTURES = (DOUBLE, _mirror(DOUBLE, "double_top", ("双顶", "Double Top"),
                               "两个高点差≤形态振幅18%；收盘低于两顶中间回调低点。", "上方供给两次拦住价格，随后中间支撑失守。"),
              HEAD, _mirror(HEAD, "head_shoulders_top", ("头肩顶", "Head and Shoulders"),
                            "三高点中间最高；双肩和两个回调低点分别相差≤形态振幅18%；收盘低于较低颈点。",
                            "买盘右侧反弹没能触及最高点，随后买方颈线防线失效。"),
              TRIPLE, _mirror(TRIPLE, "triple_top", ("三重顶", "Triple Top"),
                              "三个高点相近且双回撤低于它们；最后收盘击穿两个低点的较低值。", "同一高位连续承压，失效方向直到下破才明确。"),
              _price_shape(STRUCTURE, "ascending_triangle", "上升三角形", "Ascending Triangle", 1,
                           [95, 103, 98, 103.2, 101, 105],
                           lambda p: p[0] < p[2] < p[4] < min(p[1], p[3]) and _similar(p[1], p[3], p[1]-p[0]) and p[5] > max(p[1], p[3]),
                           "三个低点逐步抬高，双高点相差≤振幅18%，收盘越过双高点。", "平顶有人卖，但买方一次比一次早进场。"),
              _price_shape(STRUCTURE, "descending_triangle", "下降三角形", "Descending Triangle", -1,
                           [105, 97, 102, 96.8, 99, 95],
                           lambda p: p[0] > p[2] > p[4] > max(p[1], p[3]) and _similar(p[1], p[3], p[0]-p[1]) and p[5] < min(p[1], p[3]),
                           "三个高点逐步下降，双低点相差≤振幅18%，收盘跌破双低点。", "下方接盘仍在，但每次反抽都更弱。"),
              _price_shape(STRUCTURE, "symmetric_triangle", "对称三角形", "Symmetrical Triangle", 1,
                           [95, 105, 97, 103, 99, 104],
                           lambda p: p[0] < p[2] < p[4] < p[3] < p[1] and p[5] > p[3],
                           "低点上移、高点下移，最后收盘高于最近收敛高点。", "像两扇门同时合拢，市场先收缩，再向一边打开。"),
               BULL_FLAG,
              _price_shape(STRUCTURE, "cup_handle", "杯柄形态", "Cup and Handle", 1, [104, 100, 96, 100, 104.2, 101.8, 106],
                           lambda p: p[0] > p[1] > p[2] < p[3] < p[4] and _similar(p[0], p[4], p[4]-p[2])
                           and p[2] < p[5] < p[4] and p[4]-p[5] <= .5*(p[4]-p[2]) and p[6] > max(p[0], p[4]),
                           "两侧杯口接近，中间下探再回升；柄回撤≤杯深一半；收盘越过较高杯口。",
                           "旧高位的卖压经过底部换手，右侧小回撤检验剩余供给。"))


def _harmonic(key, zh, en, ab, ad, cd, bc_example=.64):
    x, a = 94, 106
    b, d = a - 12 * mean(ab), a - 12 * mean(ad)
    c = b + bc_example * (a - b)

    def match(p):
        x, a, b, c, d = p
        return x < a and d < b < c < a and ab[0] <= (a-b)/(a-x) <= ab[1] \
            and .382 <= (c-b)/(a-b) <= .886 and ad[0] <= (a-d)/(a-x) <= ad[1] and cd[0] <= (c-d)/(c-b) <= cd[1]

    return _price_shape(PRICE_ACTION, key, zh, en, 1, [x, a, b, c, d], match,
                        f"教学口径：|AB|/|XA| ∈ [{ab[0]}, {ab[1]}]，|BC|/|AB| ∈ [0.382, 0.886]，"
                        f"|AD|/|XA| ∈ [{ad[0]}, {ad[1]}]，|CD|/|BC| ∈ [{cd[0]}, {cd[1]}]；要求 X<A、D<B<C<A。"
                        "这是比例几何的候选，还需要市场结构验证。",
                        "像用刻度尺比较回撤腿；比例集中仅给出候选区域，买卖转向还需收盘验证。")


FVG = _make(PRICE_ACTION, "bull_fvg", "看涨公允价值缺口", "Bullish Fair Value Gap", 1,
            "第三根最低高于第一根最高；中间柱为阳线。与指标 smc_fvg 使用同一触发几何。",
            "快速抬价像跨过一段空台阶；后来回到缺口远端时，原来的失衡假设失效。",
            [candle(97, 98, 96, 99), candle(98, 103, 97.5, 104), candle(102, 104, 101, 105)],
            lambda p: p[-1].l > p[-3].h and up(p[-2]))
SWEEP = _make(PRICE_ACTION, "sell_liquidity_sweep", "低点流动性扫掠", "Sell-Side Liquidity Sweep", 1,
              "末柱最低跌过前两根最低，收盘重新站回前两根最低之上。",
              "像价格探到排队止损单以下又回到排队线；只能观察扫过与收回，不能推出交易者身份。",
              [stick(100), stick(101), candle(100, 101, 97, 102)],
              lambda p: p[-1].l < min(p[-2].l, p[-3].l) < p[-1].c)
PA = (_harmonic("gartley", "加特利", "Gartley", (.59, .65), (.756, .816), (1.13, 1.618)),
      _harmonic("bat", "蝙蝠形态", "Bat", (.382, .5), (.856, .916), (1.618, 2.618)),
      _harmonic("butterfly", "蝴蝶形态", "Butterfly", (.756, .816), (1.24, 1.31), (1.618, 2.24)),
      _harmonic("crab", "螃蟹形态", "Crab", (.382, .618), (1.58, 1.66), (2.24, 3.618), .87),
      FVG, _mirror(FVG, "bear_fvg", ("看跌公允价值缺口", "Bearish Fair Value Gap"),
                   "第三根最高低于第一根最低；中间柱为阴线。", "卖单快速跳过一段价格；重新填满区间削弱该失衡设想。"),
      SWEEP, _mirror(SWEEP, "buy_liquidity_sweep", ("高点流动性扫掠", "Buy-Side Liquidity Sweep"),
                     "末柱最高突破前两根最高，但收盘落回前两根最高以下。", "上破吸引追价，最后收回使高位扩张暂时失败。"))

ORDERS = _make(PRICE_ACTION, "bull_order_block", "看涨订单块", "Bullish Order Block", 1,
               "教学窗中末收突破前四根最高，且前四根至少有一根阴线；最近反向柱作为观察区间。",
               "原来有卖单的位置被随后突破。这里观察的是最后的反向柱，不能看到机构是否挂单。",
               [stick(98), stick(101), stick(99, 101), stick(100), stick(104)],
               lambda p: p[-1].c > max(b.h for b in p[-5:-1]) and any(down(b) for b in p[-5:-1]))
PA += (ORDERS, _mirror(ORDERS, "bear_order_block", ("看跌订单块", "Bearish Order Block"),
                       "教学窗中末收跌破前四根最低，且前四根至少有一根阳线；标记最近反向柱的区间。",
                       "失守前最后的反弹蜡烛成为观察区域，价格收复时重新评估。"))


def _gap(p):
    return p[-1].l > p[-2].h


def _breakaway(p):
    return p[-1].l > max(bar.h for bar in p[-4:-1])


BREAK = _make(GAP, "breakaway_up", "向上突破缺口", "Upside Breakaway Gap", 1,
              "末根最低高于前三柱最高，整根柱脱离原区间。",
              "像从旧箱体跳上新平台；跳空以后仍须观察能否留在平台之上。",
              [stick(98), stick(99), stick(99.4), stick(102.5)], _breakaway)
RUN = _make(GAP, "runaway_up", "上涨持续缺口", "Upside Runaway Gap", 1,
             "前面三根收盘逐步上涨，末根最低高于前根最高。",
             "趋势像已经在走的列车突然提速，缺口位于趋势途中而不是横盘后。",
             [stick(96), stick(98), stick(100), stick(104)], lambda p: _gap(p) and p[-4].c < p[-3].c < p[-2].c)
ISLAND = _make(GAP, "island_bottom", "底部岛形反转", "Island Bottom", 1,
                "孤立两柱的最高同时低于左、右两柱最低；右侧发生向上缺口。",
                "像两段断桥把低位成交围在岛上；回到缺口对侧会破坏隔离。",
                [stick(103), stick(98), stick(98.2), stick(103.4)],
                lambda p: max(p[-3].h, p[-2].h) < min(p[-4].l, p[-1].l))
GAPS = (BREAK, _mirror(BREAK, "breakaway_down", ("向下突破缺口", "Downside Breakaway Gap"),
                       "末根最高低于前三柱最低；形成完整向下脱离区间。", "像价格跌出原平台；能否收回缺口决定突破是否站得住。"),
        RUN, _mirror(RUN, "runaway_down", ("下跌持续缺口", "Downside Runaway Gap"),
                     "前三根收盘递减；末根最高低于前柱最低。", "连续下行中再一次出现成交断层，反弹能否填补是后续观察点。"),
        ISLAND, _mirror(ISLAND, "island_top", ("顶部岛形反转", "Island Top"),
                        "中间两柱的最低高于左、右两柱最高；右侧向下跳空。", "孤立高位成交遭遇向下缺口，追涨盘短期难回到原区间。"))

EXHAUSTION = _make(GAP, "exhaustion_top", "向上竭尽缺口", "Upside Exhaustion Gap", -1,
                   "前三根收盘上涨，随后向上全幅跳空；末根收盘回到跳空柱最低以下。",
                   "最后一批追价买盘把价格推出旧区间，随后的反转又把成交压回缺口。",
                   [stick(96), stick(98), stick(101), stick(105), stick(102)],
                   lambda p: p[-5].c < p[-4].c < p[-3].c and p[-2].l > p[-3].h and p[-1].c < p[-2].l)
STALL = _make(GAP, "volume_stall", "量增价平滞涨", "High-Volume Price Stall", -1,
              "前面三根收盘上涨；末柱实体≤全幅25%，最高创局部新高但收盘未高于前收，成交量至少为前柱1.6倍。",
              "像踩油门但车不往前：成交更热闹，收盘却没有抬高，说明更高价位有人接单也有人卖。",
              [stick(97), stick(100), stick(103), Candle(103, 105.2, 101.5, 102.8, 180)],
              lambda p: p[-4].c < p[-3].c < p[-2].c and p[-1].body <= .25 * p[-1].spread
              and p[-1].h > max(b.h for b in p[-4:-1]) and p[-1].c <= p[-2].c and p[-1].v >= 1.6 * p[-2].v)
GAPS += (EXHAUSTION, _mirror(EXHAUSTION, "exhaustion_bottom", ("向下竭尽缺口", "Downside Exhaustion Gap"),
                            "前三根收盘下跌，随后向下全幅跳空；末根收盘回到跳空柱最高以上。",
                            "急售砸出缺口，却在后续交易被买方收回。"), STALL)

RECTANGLE = _price_shape(STRUCTURE, "range_breakout", "箱体向上突破", "Rectangle Breakout", 1,
                        [97, 103, 97.2, 103.3, 96.8, 105],
                        lambda p: min(p[1], p[3]) > max(p[0], p[2], p[4])
                        and max(p[0], p[2], p[4])-min(p[0], p[2], p[4]) <= .15*(p[1]-p[0])
                        and abs(p[1]-p[3]) <= .15*(p[1]-p[0]) and p[-1] > max(p[1], p[3]),
                        "两高三低分别在箱体振幅15%的容差内聚集，触发收盘越过上沿。",
                        "箱体内反复成交消化上下两侧挂单；冲出去还要看回踩能否留在箱体外。")
WEDGE = _price_shape(STRUCTURE, "falling_wedge", "下降楔形", "Falling Wedge", 1, [107, 96, 103, 95, 100, 94, 104],
                    lambda p: p[0] > p[2] > p[4] and p[1] > p[3] > p[5]
                    and p[0] - p[1] > p[2] - p[3] > p[4] - p[5] > 0 and p[6] > p[4],
                    "三个高点、三个低点各自递降；每对振幅逐步收窄；末收越过最近高点。",
                    "价格不断下移但波动空间变窄，卖盘每次能压出的幅度缩小。")
STRUCTURES += (RECTANGLE, WEDGE, _mirror(WEDGE, "rising_wedge", ("上升楔形", "Rising Wedge"),
                                        "三高三低分别抬高且每对振幅收窄；末收跌破最近低点。",
                                        "价格继续抬高但扩张空间收窄，跌破右侧低位才是结构变化。"),
               _mirror(BULL_FLAG, "bear_flag", ("下降旗形", "Bear Flag"),
                       "旗杆跌幅≥旗面反抽的1.7倍；回抽高、低点上移；末收跌破旗面右侧低点。",
                       "下跌以后多方反攻范围有限，突破旗面反侧才观察延续。"))


def _retest(atom):
    sign = atom.direction
    before = atom.examples
    reference = (max if sign > 0 else min)(bar.c for bar in before[:-1])
    retest = stick(reference + sign * .25, reference + sign * .65, .4)
    # The first-stage shape is still checked, independent of the new trigger.
    def match(bars):
        window = bars[-len(before)-1:-1]
        level = (max if sign > 0 else min)(bar.c for bar in window[:-1])
        bar = bars[-1]
        return atom.matches(window) and bar.l <= level <= bar.h and sign * (bar.c - level) > 0

    return _make(STRUCTURE, f"{atom.key}_retest", f"{atom.zh}回踩确认", f"{atom.en} Retest", sign,
                 f"先满足 {atom.zh} 的收盘几何；下一柱振幅触及突破前极值水平，且收盘仍在突破一侧。",
                 "像越过门槛后再踩一次门沿。收盘守住旧边界，才形成区别于首次突破的确认条件。",
                 [*before, retest], match)


STRUCTURES += tuple(_retest(atom) for atom in (DOUBLE, HEAD, RECTANGLE))

ATOMS = (*SINGLES, *MULTIS, *STRUCTURES, *PA, *GAPS)
BY_ID = {atom.key: atom for atom in ATOMS}
VARIANTS = (
    ("downtrend_support", "下跌段", "After a decline", "以形态前八柱首尾收盘比较，跌幅至少3%。", lambda ret: ret <= -.03),
    ("uptrend_resistance", "上涨段", "After an advance", "以形态前八柱首尾收盘比较，涨幅至少3%。", lambda ret: ret >= .03),
    ("range", "横盘段", "After a range", "以形态前八柱首尾收盘比较，绝对变动不超过1%。", lambda ret: abs(ret) <= .01),
    ("moderate_trend", "温和趋势", "After a moderate move", "以形态前八柱首尾收盘比较，绝对变动大于1%而小于3%。",
     lambda ret: .01 < abs(ret) < .03),
)
VOLUMES = (
    ("expansion", "放量", "expansion", "触发柱成交量≥前二十柱均量1.5倍。", lambda ratio: ratio >= 1.5, 180),
    ("normal", "常量", "normal volume", "触发柱成交量≥前二十柱均量0.8倍且小于1.5倍。", lambda ratio: .8 <= ratio < 1.5, 105),
    ("contraction", "缩量", "contraction", "触发柱成交量低于前二十柱均量0.8倍。", lambda ratio: ratio < .8, 55),
)
SPECIAL_ID = "pat_bullish_engulfing_oversold_vol"


def _contexts(atom):
    if atom.key in {"hammer", "inverted_hammer"}:
        return tuple(x for x in VARIANTS if x[0] != "uptrend_resistance")
    if atom.key in {"hanging_man", "shooting_star"}:
        return tuple(x for x in VARIANTS if x[0] != "downtrend_support")
    return VARIANTS


def pattern_id(atom, context, volume):
    return f"pat_{atom.key}_{context}_{volume}"


def detect(bars, *, use_volume=True, rsi=None):
    """Return only variants whose geometry, preceding trend and volume tests all pass."""
    if len(bars) < 21 or not use_volume:
        return []
    average = mean(bar.v for bar in bars[-21:-1])
    if average <= 0:
        return []
    ratio = bars[-1].v / average
    volume = next(item[0] for item in VOLUMES if item[4](ratio))
    hits = []
    for atom in ATOMS:
        if atom.key == "volume_stall" and volume != "expansion":
            continue
        length = len(atom.examples)
        before = bars[-length - 8:-length]
        if len(before) < 8 or before[0].c <= 0 or not atom.matches(bars):
            continue
        change = before[-1].c / before[0].c - 1
        context = next(item[0] for item in VARIANTS if item[4](change))
        if context not in {item[0] for item in _contexts(atom)}:
            continue
        levels = bars[-length:]
        stop = (min(bar.l for bar in levels) if atom.direction > 0 else
                max(bar.h for bar in levels) if atom.direction < 0 else None)
        if atom is ENGULF and context == "downtrend_support" and volume == "expansion" \
                and rsi is not None and rsi[0] < 30 <= rsi[1]:
            hits.append((SPECIAL_ID, atom.key, context, stop, ratio))
        hits.append((pattern_id(atom, context, volume), atom.key, context, stop, ratio))
    return hits


def _example(atom, context, volume, trap):
    geometry = list(atom.examples)
    end = geometry[0].o
    starting = end * {"downtrend_support": 1.07, "uptrend_resistance": .94, "range": 1.004, "moderate_trend": .98}[context]
    history = [stick(starting + (end - starting) * i / 7) for i in range(8)]
    last = geometry[-1]
    geometry[-1] = Candle(last.o, last.h, last.l, last.c, volume)
    sign = atom.direction or 1
    invalid = min(bar.l for bar in geometry) if sign > 0 else max(bar.h for bar in geometry)
    neutral = atom.direction == 0
    entry = max(bar.h for bar in geometry) if neutral else last.c
    follow = stick(invalid - sign * 1.3 if trap else entry + sign * 2, last.c)
    # Earlier bars exist to define the same volume baseline, while the mini chart shows recent context.
    bars = [*history, *geometry, follow]
    signal_index = len(bars) - 2
    return {
        "title": "反例：形成后结构失效" if trap else "正例：形态形成并延续",
        "bars": [AnimationBar(t=i, o=round(b.o, 4), h=round(b.h, 4), l=round(b.l, 4), c=round(b.c, 4), v=b.v)
                 for i, b in enumerate(bars)],
        "annotations": [
            {"bar_index": signal_index, "type": "callout", "text": f"{atom.zh}触发柱。{atom.rule}"},
            {"bar_index": signal_index + 1, "type": "warning" if trap else "callout",
             "text": ("中性形态没向上确认，收盘反而跌出下边界。" if neutral else "收盘穿过形态反向边界，原方向假设失效。")
             if trap else ("后续收盘越过上边界，才确认这个演示方向。" if neutral else "后续收盘沿观察方向延续；这是合成演示，不代表胜率。")},
        ],
        "key_levels": [
            {"type": "entry", "price": entry, "label": "待确认上边界" if neutral else "触发收盘参考", "bar_index": signal_index},
            {"type": "stop_loss", "price": invalid, "label": "形态反向边界", "bar_index": signal_index},
        ],
    }


def pattern_cards():
    for atom in ATOMS:
        for context, zh, en, trend_rule, _ in _contexts(atom):
            for volume, vol_zh, vol_en, volume_rule, _, example_volume in VOLUMES:
                if atom.key == "volume_stall" and volume != "expansion":
                    continue
                ref = ["volume", "atr"]
                if atom in (ENGULF, HAMMER):
                    ref.append("rsi")
                if atom in (FVG, PA[5]):
                    ref.append("smc_fvg")
                yield KnowledgeCard(
                    card_id=pattern_id(atom, context, volume), card_type="PATTERN", pattern_id=atom.key,
                    name_zh=f"{atom.zh} · {zh} · {vol_zh}", name_en=f"{atom.en} · {en} · {vol_en}",
                    category=atom.family, subcategory=atom.zh, difficulty="ADVANCED" if atom.family == PRICE_ACTION else "INTERMEDIATE",
                    tags=[atom.zh, zh, vol_zh, atom.en, context, volume], indicator_ids=ref, trend_context=context,
                    intuitive_guide={"analogy": atom.story, "why_it_works": f"{trend_rule}{volume_rule}量能表明成交参与程度，不能单凭它断言资金身份或后续方向。",
                        "animation_script": {"scenarios": {"bullish_success": _example(atom, context, example_volume, False),
                                                           "false_breakout_trap": _example(atom, context, example_volume, True)}}},
                    quant_rag_spec={"geometric_rules": atom.rule, "synergy_indicators": [trend_rule, volume_rule, "用 ATR 比较形态宽度与近期波动，避免把窄幅噪音当作独立结构。"],
                        "entry_and_stop": {"entry_trigger": "等触发柱收盘；中性几何还需后续收盘穿越其边界。", "invalidation_stop":
                            "若后续收盘穿越形态反向边界，取消该方向假设；合成案例只演示定义。"},
                        "pitfalls": ["不以单柱外观代替趋势和量能条件；缺成交量时不认定该变体。"]},
                    provenance=["Trade Dashboard 教学规则 v1；形态几何、趋势、成交量分别判定；案例为合成序列。"],
                )
    yield _special()


def _special():
    from app.services import ta

    scenarios = {}
    for key, trap in (("bullish_success", False), ("false_breakout_trap", True)):
        shape = _example(ENGULF, "downtrend_support", 55 if trap else 180, trap)
        bars = shape["bars"]
        prefix = [bars[0].c + (17 - i) * .25 + (.6 if i % 2 == 0 else -.6) for i in range(18)]
        values = ta.rsi(ta.series([*prefix, *[bar.c for bar in bars]]), 14)[-len(bars):]
        shape["bars"] = [bar.model_copy(update={"rsi": round(float(value), 4)}) for bar, value in zip(bars, values, strict=True)]
        signal = shape["annotations"][0]
        signal["text"] = ("实体已吞没，但缩量未满足确认条件。" if trap else
                          "前柱 RSI 低于超卖边界；吞没柱收盘跨回边界，成交量达到前二十柱均量的确认倍数。")
        if trap:
            shape["key_levels"] = []
        scenarios[key] = shape
    return KnowledgeCard(
        card_id=SPECIAL_ID, card_type="PATTERN", pattern_id=ENGULF.key, trend_context="downtrend_support",
        name_zh="低位放量看涨吞没 · RSI 回到超卖线之上", name_en="High-Volume Bullish Engulfing with RSI Reclaim",
        category=MULTI, subcategory=ENGULF.zh, tags=["看涨吞没", "放量", "超卖", "RSI"], indicator_ids=["rsi", "volume", "atr"],
        intuitive_guide={"analogy": ENGULF.story, "why_it_works": "价格收回上一根实体的同时，需要更多成交参与和动量回升；仅有包裹可能只是短暂回补。",
                         "animation_script": {"scenarios": scenarios}},
        quant_rag_spec={"geometric_rules": ENGULF.rule, "synergy_indicators": [
            "形态前八柱跌幅至少3%。", "成交量≥前二十柱均量1.5倍。", "RSI(14) 由低于30恢复至至少30。"],
            "entry_and_stop": {"entry_trigger": "等吞没柱收盘，同时确认量能及 RSI 跨回阈值。",
                               "invalidation_stop": "后续收盘跌破形态两柱的最低价，取消反转假设。"},
            "pitfalls": ["缩量或 RSI 未跨回的吞没不能归为这个变体。"]},
        provenance=["TDD 11.30 技术文档 3 §4.2；本卡演示用同一 OHLCV/RSI 内核重算，案例为合成数据。"],
    )
