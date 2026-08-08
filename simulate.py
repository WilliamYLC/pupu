"""
simulate.py · Phase 2 引擎验证脚本

用"随机 bot"实现 engine.GameHandlers 的全部接口（Phase 3 会换成真 LLM），
跑通整局证明状态机无死锁、胜负/计分逻辑自洽。

用法：
    python engine.py          # 单局演示（engine __main__ 调用本文件）
    python simulate.py        # 单局详细日志 + 多局胜率统计
"""

import random
from engine import GameEngine, Player, Role, GameState


class RandomHandlers:
    """随机占位实现：仅用于验证引擎逻辑，不代表真实 AI 行为。"""

    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()

    def intro(self, player: Player, state: GameState) -> str:
        samples = ["我是%s，平时挺宅的。" % player.display_name,
                   "大家好，今天想好好玩一局。",
                   "我刚下班，有点累但很期待。",
                   "随便聊聊，别太认真哈。"]
        return self.rng.choice(samples)

    def night_tamper(self, player: Player, state: GameState) -> int | None:
        # 70% 概率发动一次篡改；选一个随机存活且非自己的玩家
        if player.tamper_used:
            return None
        if self.rng.random() > 0.7:
            return None
        candidates = [p.id for p in state.players if p.is_alive and p.id != player.id]
        return self.rng.choice(candidates) if candidates else None

    def day_statement(self, player: Player, state: GameState) -> str:
        return self.rng.choice(["我觉得还没啥线索。",
                                "昨天那件事挺可疑的。",
                                "我先听听大家怎么说。",
                                "感觉有人在演。"])

    def vote(self, player: Player, state: GameState) -> int:
        candidates = [p.id for p in state.players if p.is_alive and p.id != player.id]
        return self.rng.choice(candidates) if candidates else player.id

    def qa_answer(self, player: Player, question: str, state: GameState) -> str:
        return self.rng.choice(["呃，忘了。", "这个不好说。", "我记得不太清。", "应该是吧。"])

    def lie_detector_answers(self, player: Player, questions: list, state: GameState) -> list:
        return [self.rng.choice(["真的。", "不想说。", "你猜。", "没问题。"]) for _ in questions]

    def lynch_vote(self, player: Player, nominee: int, state: GameState) -> bool:
        return self.rng.random() < 0.5   # 50% 投淘汰

    def ambush(self, latent_player: Player, state: GameState) -> bool:
        return self.rng.random() < 0.7   # 潜伏者多数会绝杀


def run_one(rng: random.Random, verbose: bool = False) -> dict:
    players = GameEngine.build_players(rng=rng)
    eng = GameEngine(players, RandomHandlers(rng=rng), rng=rng)
    scores = eng.run()
    if verbose:
        for line in eng.state.log:
            print(line)
        print()
    return {"winners": tuple(sorted(eng.state.winners)), "scores": scores,
            "rounds": eng.state.round, "log": eng.state.log}


def run_many(n: int = 200, seed: int = 12345) -> None:
    rng = random.Random(seed)
    dist: dict = {}
    max_rounds = 0
    for _ in range(n):
        r = run_one(rng)
        w = r["winners"]
        dist[w] = dist.get(w, 0) + 1
        max_rounds = max(max_rounds, r["rounds"])
    print(f"=== 批量模拟 {n} 局（随机 bot）===")
    for k, v in sorted(dist.items(), key=lambda x: -x[1]):
        print(f"  胜方 {k}：{v} 局（{v/n:.1%}）")
    print(f"最长对局轮数：{max_rounds}（无死锁 = 全部正常终局）")


def demo_endings() -> None:
    """专门演示两种绝杀窗口结局的人类/AI 积分明细。"""
    targets = {("human", "latent"): "潜伏者绝杀（双胜：潜伏者胜+全人类胜）",
               ("ai", "latent"): "潜伏者仁慈（共存：人类败，AI与潜伏者各+50）"}
    found = {}
    rng = random.Random(99)
    for _ in range(20000):
        if len(found) == len(targets):
            break
        ps = GameEngine.build_players(rng=rng)
        e = GameEngine(ps, RandomHandlers(rng=rng), rng=rng)
        s = e.run()
        w = tuple(sorted(e.state.winners))
        if w in targets and w not in found:
            found[w] = s
    for w, label in targets.items():
        if w in found:
            s = found[w]
            print(f"=== 演示：{label}（胜方 {w}）===")
            print(f"  AI 积分：{s['ai_scores']}")
            for pid, h in s["human_scores"].items():
                tag = "潜伏者" if h["is_latent"] else "普通人类"
                print(f"  {h['name']}({tag}) 本局delta={h['delta']} | "
                      f"胜={h['won']} 存活={h['survived']} 潜伏成功={h['latent_success']} 仁慈={h['mercy']}")
            print()
        else:
            print(f"=== 演示：{label} 未在本批随机中触发 ===\n")


if __name__ == "__main__":
    print("===== 单局详细日志 =====")
    run_one(random.Random(7), verbose=True)
    print("\n")
    run_many(200)
    print("\n")
    demo_endings()
