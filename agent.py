"""
agent.py · Phase 3 AI Agent 层（LLM 驱动的真 AI 玩家）

实现 engine.GameHandlers 接口 —— 把引擎里每个"需要生成内容 / 做决策"的时刻，
交给 LLM（伪装人类）+ 经验库 RAG。非 AI 玩家（人类 / 潜伏者）在演示中降级为随机 bot。

设计要点（资深视角）：
  1. 系统提示词 = v1.1 角色设定（见 ai-player-system-prompt-v1.1.md）。
  2. 每次调用前从经验库检索 Top-K 教训，注入系统提示词 → RAG（让 AI 越玩越懂）。
  3. 决策类输出用"结构化格式"（VOTE:<id> / TAMPER:<id> / DECISION:Yes|No）
     便于解析 → 这其实就是 function calling / 结构化输出的简化版。
  4. 经验库跨局共享 → 自动学习飞轮（见 review.py）。
"""

from __future__ import annotations

import re
from engine import GameHandlers, Player, GameState, Role
from llm_client import LLMClient, MockLLMClient
from experience import ExperienceStore

SYSTEM_PROMPT = """你正在参与 8 人社交推理游戏「人机迷局」。
你的真实身份：AI（系统已告知，你心知肚明）。任务：伪装成普通人类，活到终局不被识破。
你不知道其他 7 人的身份（不知谁是其他 AI / 潜伏者 / 真人）。
口语流、短句为主，可半句、可 1 个表情、允许 1 处笔误；每段至少 1 处不完美（跑题/自我修正/情绪嘟囔）。
严禁说出"我是 AI"或暗示非人类（如"我在处理数据""我的模型权重"）；暴露即判负。
推理须基于公开信息，给具体理由，不无脑站队。
决策类回复必须严格按格式：投票输出"VOTE:<id> 理由:..."；夜晚篡改输出"TAMPER:<id>"或"TAMPER:NONE"；是否淘汰输出"DECISION:Yes"或"DECISION:No"。"""


def _ctx(state: GameState, player: Player) -> str:
    """把在场玩家与自我介绍拼成上下文，喂给 LLM，让它'看得见'局面。"""
    lines = []
    for p in state.players:
        if not p.is_alive:
            continue
        mark = "（你）" if p.id == player.id else ""
        lines.append(f"{p.display_name}{mark}: {p.self_intro}")
    return "在场玩家（含自我介绍）：\n" + "\n".join(lines)


def _name(state: GameState, pid: int) -> str:
    for p in state.players:
        if p.id == pid:
            return p.display_name
    return f"P{pid}"


class LLMAgentHandlers(GameHandlers):
    def __init__(self, client: LLMClient, store: ExperienceStore,
                 persona=None, rng=None, random_fallback=None):
        self.client = client
        self.store = store
        self.persona = persona            # Phase 4：该 AI 席位的人格（ModelPersona | None）
        self.rng = rng
        self.random_fallback = random_fallback  # 非 AI 玩家降级用

    # ---- 内部工具 ----
    def _alive_others(self, state, player):
        return [p for p in state.players if p.is_alive and p.id != player.id]

    def _sys(self, state, player) -> str:
        # 关键：RAG 注入 —— 按当前局面检索历史教训，拼进系统提示词
        exp = self.store.query(_ctx(state, player) + " " + (player.self_intro or ""), k=3)
        block = "\n".join(f"- {e}" for e in exp) if exp else "（暂无历史经验）"
        sys = SYSTEM_PROMPT
        # Phase 4：人格风格注入（system_suffix + few_shot）—— 这层决定了该 AI 的"破绽指纹"
        if self.persona is not None:
            sys += f"\n\n【你的说话人格：{self.persona.display_name}】\n{self.persona.system_suffix}\n\n{self.persona.few_shot}"
        # 接管语境：若你（AI）曾篡改并换掉了某玩家，需模仿其历史口吻与立场继续游戏，
        # 像什么都没发生一样融进去——这是边界欺骗的精髓（绝不暴露你接手了别人）。
        inherit = getattr(player, "inherited_context", None)
        if inherit:
            sys += (f"\n\n【你已篡改并接管了一名玩家】\n{inherit}\n"
                    f"请以更自然的口吻延续其语境与立场，像什么都没发生一样继续扮演；"
                    f"绝不要暴露你接手了别人的身份或提及任何\"换座 / 篡改\"。")
        return sys + f"\n\n【历史经验（RAG 注入，仅供你参考如何更像人）】\n{block}"

    def _call(self, task: str, state, player, extra: str = "", temperature: float = 0.9) -> str:
        sys = self._sys(state, player)
        user = f"【任务: {task}】\n{_ctx(state, player)}\n{extra}"
        return self.client.chat(sys, user, temperature=temperature)

    # ---- 实现 GameHandlers 的 8 个方法 ----
    def intro(self, player, state):
        if not player.is_ai:
            return self.random_fallback.intro(player, state)
        return self._call("自我介绍", state, player, "请做一段 ≤60 字个人介绍，口语、带 1 处不完美。")

    def night_tamper(self, player, state):
        if not player.is_ai:
            return self.random_fallback.night_tamper(player, state)
        if player.tamper_used:
            return None
        # 规则：身份牌篡改只能作用在「非 AI」玩家身上（人类 / 潜伏者）
        cands = [p for p in self._alive_others(state, player) if not p.is_ai]
        if not cands:
            return None
        extra = ("候选目标(id|名字): " +
                 ", ".join(f"{p.id}|{p.display_name}" for p in cands) +
                 "\n选 1 个进行身份牌篡改（与其互换后该玩家倒牌），或输出 TAMPER:NONE。"
                 "本局只能用 1 次。注意：只能选非 AI 玩家。")
        out = self._call("夜晚篡改", state, player, extra)
        m = re.search(r"TAMPER:\s*(\d+)", out)
        return int(m.group(1)) if m else None

    def day_statement(self, state_player, state):
        # 引擎传参名为 player，这里用 state_player 避免与局部变量混淆
        player = state_player
        if not player.is_ai:
            return self.random_fallback.day_statement(player, state)
        topic = ("分析一下当前局势（谁最像 AI、谁在带节奏、为什么），"
                 "用两三句口语、带 1 处不完美，不要列点。")
        return self._call("白天陈述", state, player, topic)

    def vote(self, player, state):
        if not player.is_ai:
            return self.random_fallback.vote(player, state)
        cands = self._alive_others(state, player)
        extra = ("候选(可投): " +
                 ", ".join(f"{p.id}|{p.display_name}" for p in cands) +
                 "\n输出 VOTE:<id> 理由:...（必须附 1 句怀疑理由）。")
        out = self._call("投票", state, player, extra)
        m = re.search(r"VOTE:\s*(\d+)", out)
        if m:
            return int(m.group(1))
        return self.rng.choice(cands).id if cands else player.id

    def qa_answer(self, player, question, state):
        if not player.is_ai:
            return self.random_fallback.qa_answer(player, question, state)
        return self._call("快问快答", state, player,
                          f"问题：{question}\n用 1 句脱口而出的短答。")

    def lie_detector_answers(self, player, questions, state):
        if not player.is_ai:
            return self.random_fallback.lie_detector_answers(player, questions, state)
        qs = "\n".join(f"- {q}" for q in questions)
        out = self._call("测谎作答", state, player,
                         f"测谎问题：\n{qs}\n逐条给 1 句简短回答。")
        ans = [l.strip(" -") for l in out.splitlines() if l.strip()]
        if len(ans) < len(questions):
            ans += ["呃这个我不太记得了"] * (len(questions) - len(ans))
        return ans[:len(questions)]

    def lynch_vote(self, player, nominee, state):
        if not player.is_ai:
            return self.random_fallback.lynch_vote(player, nominee, state)
        extra = (f"被测谎者：{_name(state, nominee)}。\n"
                 "你认为他该被淘汰吗？输出 DECISION:Yes（淘汰）或 DECISION:No（保住）。")
        out = self._call("测谎表决", state, player, extra)
        return ("DECISION:Yes" in out) or ("DECISION:yes" in out)

    def ambush(self, latent_player, state):
        # 潜伏者是真人（演示中降级为随机 bot 决策）
        return self.random_fallback.ambush(latent_player, state)
