"""
simulate_phase3.py · Phase 3 端到端演示（离线可跑）

流程：
  1. 用 LLM Agent（Mock 离线）驱动 2 个真 AI；人类 / 潜伏者用随机 bot。
  2. 每局结束跑复盘 → 写入经验库（飞轮开始累积）。
  3. 第 2 局起，AI 开局会注入历史教训 → 演示 RAG 飞轮生效。

验证目标：
  - Agent 层正确实现 engine.GameHandlers（整局无异常、无死锁）。
  - 经验库随局数增长，且后续对局确实检索到历史教训（RAG 注入可见）。

要接真实 LLM：把 MockLLMClient() 换成 OpenAICompatClient()
（并设置环境变量 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL）。
Agent 层 / 复盘层代码无需改动。
"""

from __future__ import annotations

import random

from engine import GameEngine
from simulate import RandomHandlers
from llm_client import MockLLMClient
from experience import ExperienceStore
from agent import LLMAgentHandlers
from review import review_game


def run_games(n: int = 3, seed: int = 2026):
    rng = random.Random(seed)
    store = ExperienceStore()                 # 跨局共享 = 飞轮
    client = MockLLMClient(rng=random.Random(seed))

    for g in range(1, n + 1):
        players = GameEngine.build_players(rng=rng)
        handlers = LLMAgentHandlers(
            client, store, rng=rng,
            random_fallback=RandomHandlers(rng=rng),
        )
        eng = GameEngine(players, handlers, rng=rng)
        eng.run()

        # 看一眼本局是否注入了历史经验（飞轮可见性）
        injected = store.query("在场玩家 自我介绍 昨天干了啥", k=3)
        print(f"\n===== 第 {g} 局 =====")
        print(f"  胜方阵营：{sorted(eng.state.winners)}")
        print(f"  开局注入的历史经验条数：{len(injected)}")
        for line in eng.state.log[:4]:
            print("   ", line)

        # 复盘 → 写入经验库（飞轮累积）
        lessons = review_game(eng.state, client, store, source_game=g)
        print(f"  复盘新增经验 {len(lessons)} 条：")
        for l in lessons:
            print(f"    #{l['id']} [{l['tags']}] {l['lesson']}")
        print(f"  经验库累计：{len(store.entries)} 条")

    print("\n===== 经验库最终内容（飞轮产物：越玩越懂的'策略记忆'）=====")
    for e in store.entries:
        print(f"  #{e['id']} (局{e['source_game']}) {e['lesson']}")


if __name__ == "__main__":
    run_games(3)
