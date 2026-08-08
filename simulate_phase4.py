"""
simulate_phase4.py · Phase 4 多模型同场比赛演示

跑多局，每局由 2 个不同人格（模型）的真 AI 同场，
人类/潜伏者由随机 bot 填充；累积每个模型（人格）的排行榜积分，
演示：① 不同破绽指纹肉眼可见；② RAG 飞轮跨局生效；③ "模型之间的比赛"。

运行：python simulate_phase4.py
"""

from __future__ import annotations

import os
import random

from engine import GameEngine, GameHandlers, Player, Role
from agent import LLMAgentHandlers
from llm_client import MockLLMClient
from experience import ExperienceStore
from review import review_game
from simulate import RandomHandlers
from persona import PERSONAS, pick_two

HERE = os.path.dirname(os.path.abspath(__file__))


# ---- 路由层：按 AI 座位把每个时刻交给对应人格的 Agent ----
class MatchHandlers(GameHandlers):
    def __init__(self, agents: dict, bots: RandomHandlers):
        self.agents = agents
        self.bots = bots

    def _ctrl(self, player: Player):
        if player.is_ai:
            return self.agents.get(player.id, self.bots)
        return self.bots

    def intro(self, p, s):
        return self._ctrl(p).intro(p, s)

    def night_tamper(self, p, s):
        return self._ctrl(p).night_tamper(p, s)

    def day_statement(self, p, s):
        return self._ctrl(p).day_statement(p, s)

    def vote(self, p, s):
        return self._ctrl(p).vote(p, s)

    def qa_answer(self, p, q, s):
        return self._ctrl(p).qa_answer(p, q, s)

    def lie_detector_answers(self, p, qs, s):
        return self._ctrl(p).lie_detector_answers(p, qs, s)

    def lynch_vote(self, p, nom, s):
        return self._ctrl(p).lynch_vote(p, nom, s)

    def ambush(self, p, s):
        return self._ctrl(p).ambush(p, s)


def show_persona_samples():
    """直观展示三种人格的破绽指纹差异（离线 Mock 生成）。"""
    print("=" * 64)
    print("三种人格的「破绽指纹」抽样（离线 Mock 生成，可见差异）")
    print("=" * 64)
    for pe in PERSONAS.values():
        cli = MockLLMClient(persona=pe, rng=random.Random(7))
        intro = cli.chat("sys", "【任务: 自我介绍】\n小南（你）在本局，请做自我介绍。")
        stmt = cli.chat("sys", "【任务: 白天陈述】\n用两三句说说你昨天干了啥")
        print(f"\n● {pe.display_name} ｜ {pe.tagline}")
        print(f"  破绽：{pe.tell}")
        print(f"  自我介绍：{intro}")
        print(f"  白天陈述：{stmt}")


def run_one_game(pair, store, coach_client, rng):
    players = GameEngine.build_players(rng=rng, ai_personas=pair)
    persona_clients = {pe.key: MockLLMClient(persona=pe, rng=random.Random())
                       for pe in pair}
    agents = {}
    for p in players:
        if p.is_ai:
            persona = next(pe for pe in pair if pe.display_name == p.model_name)
            agents[p.id] = LLMAgentHandlers(
                persona_clients[persona.key], store, persona=persona,
                rng=rng, random_fallback=RandomHandlers(rng=rng))
    handlers = MatchHandlers(agents, RandomHandlers(rng=rng))
    eng = GameEngine(players, handlers, rng=rng)
    scores = eng.run()
    # 飞轮：用无人格 coach 生成教训，避免污染经验库
    review_game(eng.state, coach_client, store, source_game=None)
    return scores, players


def main():
    show_persona_samples()

    # 3 个人格的两两组合（覆盖所有模型对决）
    keys = list(PERSONAS.keys())
    pairs = []
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            pairs.append([PERSONAS[keys[i]], PERSONAS[keys[j]]])

    N = 30  # 总对局数
    store = ExperienceStore(HERE + "/experience.jsonl")
    coach_client = MockLLMClient()  # 无人格，用于复盘教练

    # 排行榜累积
    board = {pe.display_name: {"games": 0, "score_sum": 0, "wins": 0,
                               "survived": 0} for pe in PERSONAS.values()}

    rng = random.Random(2026)
    dist = {"human": 0, "ai": 0, "latent": 0}
    for g in range(N):
        pair = pairs[g % len(pairs)]
        scores, players = run_one_game(pair, store, coach_client, rng)
        # 胜方统计
        winners = scores["winners"]
        if "latent" in winners and "human" in winners:
            dist["latent"] += 1
        elif "ai" in winners and "latent" in winners:
            dist["ai"] += 1  # 仁慈共存记 ai 侧
        elif "ai" in winners:
            dist["ai"] += 1
        else:
            dist["human"] += 1
        # 按人格累积
        for pe in pair:
            name = pe.display_name
            sc = scores["ai_scores"].get(name, 0)
            b = board[name]
            b["games"] += 1
            b["score_sum"] += sc
            if sc > 0:
                b["wins"] += 1
            ai_player = next(p for p in players if p.is_ai and p.model_name == name)
            if ai_player.is_alive:
                b["survived"] += 1

    print("\n" + "=" * 64)
    print(f"多模型比赛 · {N} 局模拟（随机 bot 填充人类/潜伏者）")
    print("=" * 64)
    print("胜方分布：", {k: f"{v} ({v/N:.0%})" for k, v in dist.items()})
    print("\n模型排行榜（按平均积分排序）：")
    ranked = sorted(board.items(), key=lambda kv: kv[1]["score_sum"], reverse=True)
    print(f"  {'模型':<14}{'局':>4}{'胜':>5}{'存活':>6}{'总积分':>8}{'均分':>8}")
    for name, b in ranked:
        avg = b["score_sum"] / b["games"] if b["games"] else 0
        print(f"  {name:<14}{b['games']:>4}{b['wins']:>5}{b['survived']:>6}"
              f"{b['score_sum']:>8}{avg:>8.1f}")
    print(f"\n经验库累计教训条数：{len(store)}（飞轮跨局生效）")
    print("注：随机 bot 下各模型差异主要体现'破绽指纹'与'风格'，"
          "真实 LLM + 调校后差异会更显著。")


if __name__ == "__main__":
    main()
