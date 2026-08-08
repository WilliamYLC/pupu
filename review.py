"""
review.py · 自动学习飞轮（每局结束 AI 自我复盘）

每个真 AI 玩家赛后反思：哪些发言被识破 / 被信任，提炼 1 条可复用策略，
写入经验库（experience.py）。下一局开局时该教训会被 RAG 检索注入提示词
→ 形成"越玩越懂"的进化飞轮。技术映射：复盘 Prompt = 让 LLM 总结教训；
经验库 = RAG 长期记忆；排行榜（胜/负积分）= 驱动模型间竞争。

注意：本文件只负责"生成教训 + 写入"。真正的'越玩越像人'来自
多局累积后的经验库 —— 这是你（力诚）在 Phase 1 提出的飞轮设计。
"""

from __future__ import annotations

from experience import ExperienceStore
from llm_client import LLMClient


def review_game(state, client: LLMClient, store: ExperienceStore,
                source_game: int | None = None) -> list[dict]:
    """为一局里每个真 AI 生成 1 条教训并写入经验库。返回新增条目列表。"""
    lessons = []
    for p in state.players:
        if not p.is_ai:
            continue
        caught = not p.is_alive            # 简化：出局 = 被识破
        marker = "被识破出局" if caught else "存活到终局"
        hist = "\n".join(state.log)
        sys = ("你是「人机迷局」的赛后教练。请基于一局对局记录，为某个 AI 玩家"
               "提炼 1 条最短可复用的'伪装人类'策略教训（≤40 字，不要解释、不要列表）。")
        user = (f"【任务: 复盘】【结果: {marker}】"
                f"【本局阵营结果: {sorted(state.winners)}】\n"
                f"该 AI 玩家：{p.display_name}\n"
                f"对局记录（节选）：\n{hist[-2000:]}\n"
                f"输出 1 条教训。")
        out = client.chat(sys, user, temperature=0.7)
        lesson = out.strip().splitlines()[0].strip() if out.strip() else "保持口语、别太顺滑。"
        e = store.add(
            situation=f"AI玩家{p.display_name} 终局{marker}",
            lesson=lesson,
            tags=["伪装", "复盘", "出局" if caught else "存活"],
            source_game=source_game,
        )
        lessons.append(e)
    return lessons
