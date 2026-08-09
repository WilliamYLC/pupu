"""
engine.py · 人机迷局 游戏引擎内核（Phase 2）

把 v0.4 规则变成一台可运行的状态机。
设计原则：内核只管"真相"——身份、出局、胜负、计分。
         发话内容（AI 生成 / 人类输入 / 问题生成）全部通过 handlers 接口注入，
         本 Phase 不实现，留给 Phase 3 的 AI Agent 层。

运行验证见 simulate.py（用随机 bot 跑通整局）。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

import question_bank
from enum import Enum
from typing import Optional, Protocol


# ============================================================
# 一、枚举：身份 与 阶段
# ============================================================

class Role(str, Enum):
    """底层身份（真相，永不改变，决定胜负）。"""
    REAL_AI = "real_ai"   # 真 AI（LLM 驱动，伪装人类）
    LATENT = "latent"     # 潜伏者（真人假扮 AI）
    HUMAN = "human"       # 普通人类（纯真人）


class Phase(str, Enum):
    """游戏阶段状态机。"""
    INTRO = "intro"               # 前置自我介绍
    NIGHT = "night"               # 夜晚：真 AI 身份牌篡改
    DAY_STATEMENT = "day_statement"  # 白天结构化陈述
    DAY_QA = "day_qa"             # 随机快问快答
    DAY_COLLAB = "day_collab"     # 协作小任务
    DAY_VOTE = "day_vote"         # 带理由投票 → 上测谎台
    DAY_LYNCH = "day_lynch"       # 测谎台 → 二次投票 → 淘汰
    END = "end"                   # 结算


# ============================================================
# 二、数据模型（真相源）
# ============================================================

@dataclass
class Player:
    id: int
    display_name: str
    underlying_role: Role      # 真身：决定胜负，永不改
    is_ai: bool                # 是否由 LLM 驱动（2 真 AI = True）
    model_name: Optional[str] = None   # 接 Phase 3：哪个模型/agent
    is_alive: bool = True
    tamper_used: bool = False         # 本局是否已用"身份牌篡改"（每 AI 每局 1 次）
    self_intro: str = ""              # 自我介绍（问题库触发源）
    impersonating: Optional[str] = None  # 顶替了谁的席位（叙事混淆层，不影响胜负）
    mimic_target: Optional[int] = None   # 篡改后接管的玩家座位 id（AI 模仿其语境用）
    inherited_context: Optional[str] = None  # 接管玩家的历史发言（喂给 AI 续接语境）


@dataclass
class GameState:
    players: list
    phase: Phase = Phase.INTRO
    round: int = 0
    nominee: Optional[int] = None     # 当前被推上测谎台的玩家 id
    winner: Optional[str] = None      # 主胜方描述（兼容旧逻辑/日志）
    winners: set = field(default_factory=set)   # 胜方阵营集合（支持双胜，如 {latent, human}）
    latent_success: bool = False      # 潜伏者是否绝杀成功
    mercy_player: Optional[int] = None  # 仁慈（不绝杀）的潜伏者 id
    log: list = field(default_factory=list)


# ============================================================
# 三、handlers 接口（Phase 3 注入真 LLM；本 Phase 由 simulate 用随机实现）
# ============================================================

class GameHandlers(Protocol):
    def intro(self, player: Player, state: GameState) -> str: ...
    def night_tamper(self, player: Player, state: GameState) -> Optional[int]: ...
    def day_statement(self, player: Player, state: GameState) -> str: ...
    def vote(self, player: Player, state: GameState) -> int: ...
    def qa_answer(self, player: Player, question: str, state: GameState) -> str: ...
    def lie_detector_answers(self, player: Player, questions: list, state: GameState) -> list: ...
    def lynch_vote(self, player: Player, nominee: int, state: GameState) -> bool: ...
    def ambush(self, latent_player: Player, state: GameState) -> bool: ...


# ============================================================
# 四、引擎主类
# ============================================================

class GameEngine:
    def __init__(self, players: list[Player], handlers: GameHandlers, rng: random.Random | None = None):
        self.players = players
        self.handlers = handlers
        self.state = GameState(players=players, phase=Phase.INTRO, round=0)
        self.rng = rng or random.Random()
        self._get_cache = {p.id: p for p in players}

    # ---- 工具 ----
    def _get(self, pid: int) -> Player | None:
        return self._get_cache.get(pid)

    def log(self, msg: str):
        self.state.log.append(msg)

    def _alive(self) -> list[Player]:
        return [p for p in self.players if p.is_alive]

    def _kill(self, player: Player):
        player.is_alive = False
        self.log(f"  ⚰ {player.display_name} 出局，翻牌：{player.underlying_role.value}")

    # ---- 角色分配（也可由外部指定，便于测试）----
    @staticmethod
    def build_players(n_ai: int = 2, n_latent: int = 1, n_human: int = 5,
                      rng: random.Random | None = None,
                      ai_personas: list | None = None) -> list[Player]:
        rng = rng or random.Random()
        roles = [Role.REAL_AI] * n_ai + [Role.LATENT] * n_latent + [Role.HUMAN] * n_human
        rng.shuffle(roles)
        players, ai_idx = [], 0
        for i, r in enumerate(roles):
            is_ai = (r == Role.REAL_AI)
            # Phase 4：每个真 AI 席位可挂一个人格（ModelPersona），
            # 其 display_name 直接作为排行榜键 → 实现"模型之间的比赛"。
            if is_ai and ai_personas is not None and ai_idx < len(ai_personas):
                model = ai_personas[ai_idx].display_name
            else:
                model = f"model_{ai_idx}" if is_ai else None
            if is_ai:
                ai_idx += 1
            players.append(Player(id=i, display_name=f"座位{i+1}",
                                  underlying_role=r, is_ai=is_ai, model_name=model))
        return players

    # ============================================================
    # 五、阶段实现
    # ============================================================

    def _phase_intro(self):
        self.state.phase = Phase.INTRO
        self.log("=== 阶段：前置自我介绍 ===")
        for p in self.players:
            p.self_intro = self.handlers.intro(p, self.state)
            self.log(f"  [{p.display_name}] {p.self_intro}")

    def _phase_night(self):
        """夜晚：真 AI 身份牌篡改（每 AI 每局 1 次）。含双 AI 冲突规则。"""
        self.state.phase = Phase.NIGHT
        self.state.round += 1
        self.log(f"=== 阶段：夜晚 N{self.state.round} ===")

        # 1) 收集每个存活真 AI 的篡改目标（合法性校验在引擎兜底）
        actions: dict[int, int] = {}
        for p in self._alive():
            if p.is_ai and not p.tamper_used:
                tgt = self.handlers.night_tamper(p, self.state)
                if tgt is not None:
                    tp = self._get(tgt)
                    # 规则：不可选已倒牌者、不可选自己
                    if tp is not None and tp.is_alive and tp.id != p.id:
                        actions[p.id] = tgt
                    # 非法目标：技能保留（不消耗、不发动）

        # 2) 冲突检测（工程从严版：任意两操作作用域有交集即双失败）
        #    规则字面："同一人被双方选中，或两人互相选中"。
        failed: set[int] = set()
        pairs = list(actions.items())
        for i in range(len(pairs)):
            for j in range(i + 1, len(pairs)):
                a1, t1 = pairs[i]
                a2, t2 = pairs[j]
                if t1 == t2 or (t1 == a2 and t2 == a1) or t1 == a2 or t2 == a1:
                    failed.add(a1)
                    failed.add(a2)

        # 3) 生效 / 失败
        for ai_id, tgt_id in pairs:
            ai, tgt = self._get(ai_id), self._get(tgt_id)
            if ai_id in failed:
                self.log(f"  AI#{ai_id} 篡改因冲突失败，技能保留（下夜可再发动）")
                continue
            ai.tamper_used = True
            tgt.is_alive = False
            ai.impersonating = tgt.display_name
            self.log(f"  AI#{ai_id} 篡改身份牌：与 {tgt.display_name} 互换，"
                     f"{tgt.display_name} 倒牌（真身 {tgt.underlying_role.value} 翻牌）")

    def _phase_day_statement(self):
        self.state.phase = Phase.DAY_STATEMENT
        self.log("=== 阶段：白天·结构化陈述 ===")
        for p in self._alive():
            txt = self.handlers.day_statement(p, self.state)
            self.log(f"  [{p.display_name}] {txt}")

    def _phase_day_qa(self):
        """随机快问快答（问题库按 intro 跳略相关题，每人不同）。"""
        self.state.phase = Phase.DAY_QA
        self.log("=== 阶段：白天·随机快问快答 ===")
        used: set = set()
        for p in self._alive():
            q = question_bank.pick_for_player(self.rng, p, used)
            used.add(q)
            a = self.handlers.qa_answer(p, q, self.state)
            self.log(f"  QA [{p.display_name}] {q} → {a}")

    def _phase_day_collab(self):
        self.state.phase = Phase.DAY_COLLAB
        self.log("=== 阶段：白天·协作任务（占位：全员接龙编故事）===")

    def _phase_day_vote(self):
        """带理由投票 → 最高票者上测谎台（平票随机）。"""
        self.state.phase = Phase.DAY_VOTE
        self.log("=== 阶段：白天·带理由投票 ===")
        alive = self._alive()
        votes: dict[int, int] = {}
        for p in alive:
            tgt = self.handlers.vote(p, self.state)
            tp = self._get(tgt)
            if tp is not None and tp.is_alive and tp.id != p.id:
                votes[tgt] = votes.get(tgt, 0) + 1
        if not votes:
            self.state.nominee = None
            return
        maxc = max(votes.values())
        top = [t for t, c in votes.items() if c == maxc]
        nominee = top[0] if len(top) == 1 else self.rng.choice(top)
        if len(top) > 1:
            self.log(f"  投票平票 {[self._get(t).display_name for t in top]}，随机选 {self._get(nominee).display_name}")
        self.state.nominee = nominee
        self.log(f"  → {self._get(nominee).display_name} 被推上测谎台")

    def _phase_day_lynch(self):
        """测谎台：被测谎者答 3 问 → 全员二次投票淘汰/保住。"""
        self.state.phase = Phase.DAY_LYNCH
        self.log("=== 阶段：白天·测谎台 ===")
        nominee = self.state.nominee
        if nominee is None:
            return
        np = self._get(nominee)
        questions = question_bank.pick_questions(self.rng, 3)
        answers = self.handlers.lie_detector_answers(np, questions, self.state)
        self.log(f"  [{np.display_name}] 测谎作答：{answers}")
        elim = save = 0
        for p in self._alive():
            if p.id == nominee:
                continue
            if self.handlers.lynch_vote(p, nominee, self.state):
                elim += 1
            else:
                save += 1
        if elim > save:
            self._kill(np)
            self.log(f"  → 测谎台表决：淘汰 {np.display_name}（{elim}:{save}）")
        else:
            self.log(f"  → 测谎台表决：保住 {np.display_name}（{elim}:{save}）")

    # ============================================================
    # 六、胜负判定（每次出局后调用）
    # ============================================================

    def _check_win(self) -> bool:
        alive = self._alive()
        alive_ai = [p for p in alive if p.underlying_role == Role.REAL_AI]
        alive_human = [p for p in alive if p.underlying_role == Role.HUMAN]
        alive_latent = [p for p in alive if p.underlying_role == Role.LATENT]

        # 人类胜：2 名真 AI 均出局
        if len(alive_ai) == 0:
            self.state.winners = {"human"}
            self.state.winner = "human"
            self.state.phase = Phase.END
            self.log("★ 胜负判定：人类胜（2 名真 AI 均被淘汰）")
            return True

        # 绝杀窗口：仅剩 {潜伏者, 1 真 AI}
        if len(alive) == 2 and len(alive_latent) == 1 and len(alive_ai) == 1:
            latent = alive_latent[0]
            if self.handlers.ambush(latent, self.state):
                self._kill(alive_ai[0])
                # 潜伏者绝杀 → 潜伏者胜 + 全人类也算获胜（双胜）
                self.state.winners = {"latent", "human"}
                self.state.winner = "latent"
                self.state.latent_success = True
                self.state.phase = Phase.END
                self.log("★ 胜负判定：潜伏者绝杀成功 → 潜伏者胜 + 全人类获胜（双胜）")
                return True
            else:
                # 潜伏者仁慈（不绝杀）→ 人类失败，AI 与潜伏者共存到终局
                self.state.winners = {"ai", "latent"}
                self.state.winner = "ai"
                self.state.mercy_player = latent.id
                self.state.phase = Phase.END
                self.log("★ 胜负判定：潜伏者仁慈（不绝杀）→ 人类失败，AI 与潜伏者共存，各+50，潜伏者仁慈+1")
                return True

        # AI 胜：① 所有人类（含潜伏者）出局
        if len(alive_human) == 0 and len(alive_latent) == 0:
            self.state.winners = {"ai"}
            self.state.winner = "ai"
            self.state.phase = Phase.END
            self.log("★ 胜负判定：AI 胜（所有人类含潜伏者均出局）")
            return True

        # AI 胜：② 仅剩 1 真 AI + 1 普通人类（非潜伏者）
        if len(alive) == 2 and len(alive_ai) == 1 and len(alive_human) == 1 and len(alive_latent) == 0:
            self.state.winners = {"ai"}
            self.state.winner = "ai"
            self.state.phase = Phase.END
            self.log("★ 胜负判定：AI 胜（仅剩 1 真 AI + 1 普通人类）")
            return True

        return False

    # ============================================================
    # 七、计分（终局，逐 AI 叠加）
    # ============================================================

    def _score(self) -> dict:
        winners = self.state.winners
        latent_success = self.state.latent_success
        mercy = self.state.mercy_player
        coexist = ("ai" in winners and "latent" in winners and "human" not in winners)
        human_won = "human" in winners

        # ---- AI 积分（model 排行榜）----
        if "latent" in winners and "human" in winners:   # 潜伏者绝杀 → 被击败
            ai_win = -100
        elif coexist:                                       # 仁慈共存：AI 拿 +50 单独算
            ai_win = 0
        elif "ai" in winners:
            ai_win = +1
        elif "human" in winners:
            ai_win = -2
        else:
            ai_win = 0

        ai_scores = {}
        alive_ai_count = sum(1 for p in self.players if p.is_ai and p.is_alive)
        for p in self.players:
            if not p.is_ai:
                continue
            pts = ai_win
            if coexist:
                pts += 50               # 活到最后共存奖励（替代原存活分）
            elif p.is_alive:
                pts += 10 if alive_ai_count == 1 else 5   # 单活+10；双活各+5
            ai_scores[p.model_name or f"ai_{p.id}"] = pts

        # ---- 人类积分（玩家排行榜）----
        human_scores = {}
        for p in self.players:
            if p.is_ai:
                continue
            is_latent = (p.underlying_role == Role.LATENT)
            won = human_won
            survived = p.is_alive
            latent_ok = (is_latent and latent_success)
            delta = 1 if won else -1
            if latent_ok:
                delta += 100           # 潜伏成功
            if survived:
                delta += 5             # 活到最后
            if coexist and is_latent:
                delta += 50            # 仁慈共存奖励
            human_scores[p.id] = {
                "name": p.display_name,
                "is_latent": is_latent,
                "participated": 1,
                "won": won,
                "survived": survived,
                "latent_success": latent_ok,
                "mercy": (is_latent and mercy is not None),
                "delta": delta,
            }

        return {
            "winners": sorted(winners),
            "ai_scores": ai_scores,
            "human_scores": human_scores,
            "latent_success": latent_success,
            "mercy_player": mercy,
        }

    # ============================================================
    # 八、主循环
    # ============================================================

    def run(self) -> dict:
        self._phase_intro()
        while self.state.phase != Phase.END:
            self._phase_night()
            if self._check_win():
                break
            self._phase_day_statement()
            self._phase_day_qa()
            self._phase_day_collab()
            self._phase_day_vote()
            if self._check_win():
                break
            self._phase_day_lynch()
            if self._check_win():
                break
        scores = self._score()
        human_delta = {k: v["delta"] for k, v in scores["human_scores"].items()}
        self.log("=== 终局结算 ===")
        self.log(f"  胜方阵营：{self.state.winners}")
        self.log(f"  AI 积分：{scores['ai_scores']}")
        self.log(f"  人类积分：{human_delta}")
        return scores


# 便于直接 `python engine.py` 时也能跑一个演示
if __name__ == "__main__":
    from simulate import RandomHandlers
    rng = random.Random(42)
    players = GameEngine.build_players(rng=rng)
    eng = GameEngine(players, RandomHandlers(rng=rng), rng=rng)
    eng.run()
    for line in eng.state.log:
        print(line)
