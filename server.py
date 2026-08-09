"""
server.py · Phase 5a 实时多人 WebSocket 服务端

把已验证的 engine.py（规则状态机）+ agent.py（LLM 扮人）+ experience.py（RAG 飞轮）
接到真实的 WebSocket 上，让游戏「能真正打开」。

设计要点：
  - 引擎的 run() 是同步整局循环；本服务把它放进「游戏线程」，
    人类玩家的输入通过「线程安全请求/响应」桥接到 WebSocket。
  - 人类玩家经 WebSocket 输入；真 AI 经 LLM Agent（默认离线 Mock，无需 key）；
    空位由随机 bot 填充。
  - 交互纯净硬约束：进房前由前端弹窗披露 AI 身份（见 index.html），
    游戏开始后再无中途弹窗；此服务端只收/发游戏内事件。
  - 结束后调用 review_game() 把教训写回经验库 → 自动学习飞轮（直播）。

运行：python server.py  →  打开 http://localhost:8000
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import websockets

from engine import GameEngine, GameHandlers, Player, Role, Phase
from agent import LLMAgentHandlers
from llm_client import MockLLMClient
from experience import ExperienceStore
from review import review_game
from simulate import RandomHandlers
from persona import PERSONAS, pick_two

HTTP_PORT = 8000
WS_PORT = 8001
HERE = os.path.dirname(os.path.abspath(__file__))


# ============================================================
# 房间：管理连接、人类输入桥接、广播
# ============================================================
class Room:
    def __init__(self):
        self.clients: dict[int, object] = {}   # seat -> ws
        self.human_ids: set[int] = set()                        # 由真人控制的座位
        self.lock = threading.Lock()
        self.pending: dict[int, dict] = {}                      # seat -> {event, value}
        self.loop: asyncio.AbstractEventLoop | None = None
        self.started = False
        self.engine: GameEngine | None = None

    # ---- 广播（从游戏线程安全调用）----
    def emit(self, msg: dict):
        if self.loop is None:
            return
        data = json.dumps(msg, ensure_ascii=False)
        for ws in list(self.clients.values()):
            asyncio.run_coroutine_threadsafe(ws.send(data), self.loop)

    # ---- 定向发送（仅某座位可见：私密信息用，绝不下公屏）----
    def emit_to(self, seat: int, msg: dict):
        if self.loop is None:
            return
        ws = self.clients.get(seat)
        if ws is None:
            return
        data = json.dumps(msg, ensure_ascii=False)
        asyncio.run_coroutine_threadsafe(ws.send(data), self.loop)

    # ---- 向人类请求输入，阻塞直到回应（游戏线程调用）----
    def ask_human(self, seat: int, request: dict):
        ev = threading.Event()
        with self.lock:
            self.pending[seat] = {"event": ev, "value": None}
        self.emit({"type": "request", "seat": seat, "request": request})
        ev.wait(timeout=request.get("timeout", 60))
        with self.lock:
            p = self.pending.pop(seat, {})
        return p.get("value")

    # ---- WebSocket 线程收到人类回应（asyncio 线程调用）----
    def deliver(self, seat: int, value):
        with self.lock:
            p = self.pending.get(seat)
        if p:
            p["value"] = value
            p["event"].set()

    def snapshot(self, state) -> dict:
        players = []
        for p in state.players:
            entry = {
                "id": p.id,
                "name": p.display_name,
                "alive": p.is_alive,
            }
            # 倒牌即翻牌：出局者公开其真实身份（这是玩家投票/推理的线索，属公开信息）。
            # 仅在「已出局」时附带，存活者绝不泄漏身份——谁是谁、有没有换人，全靠发言推断。
            if not p.is_alive:
                entry["revealed"] = p.underlying_role.value
            players.append(entry)
        return {
            "type": "state",
            "phase": state.phase.value,
            "round": state.round,
            "nominee": state.nominee,
            "players": players,
        }


# ============================================================
# WSHandlers：实现 engine.GameHandlers，把每个时刻路由到
#   AI 代理 / 人类桥接 / 随机 bot，并流式广播事件
# ============================================================
class WSHandlers(GameHandlers):
    def __init__(self, room: Room, agents: dict, bots: RandomHandlers):
        self.room = room
        self.agents = agents          # seat -> LLMAgentHandlers（Phase 4：按人格分建）
        self.bots = bots
        self._last_phase = None
        self._night_alive = set()     # 进入夜晚时的存活快照（用于天亮比对"昨夜谁倒牌"）
        self._day_alive = set()       # 进入白天时的存活快照（用于夜晚前比对"白天谁被淘汰"）
        self.speech_log: dict[int, list] = {}   # 座位 -> 该玩家历史发言（供 AI 篡改后模仿语境）

    # AI「思考」延迟区间（秒，随机）：让 AI 发言像真人在分析，而非秒回
    _AI_THINK = {
        "intro": (1.5, 3.0),
        "day_statement": (3.0, 6.0),
        "qa": (1.5, 3.0),
        "vote": (2.0, 4.0),
        "lie": (2.0, 4.0),
        "lynch": (1.5, 3.0),
    }
    _ROLE_CN = {"real_ai": "真AI", "latent": "潜伏者", "human": "人类"}  # 仅结算/私用

    def _ai_think(self, phase_key: str):
        lo, hi = self._AI_THINK.get(phase_key, (1.5, 3.0))
        time.sleep(random.uniform(lo, hi))

    def _announce_death(self, state, pid: int):
        """公布一名出局玩家的真实身份（倒牌翻牌）。

        关键约束：只说「谁倒了 + 真身」，绝不提死亡机制（被篡改 / 被投票 / 换座），
        因此玩家无从得知 AI 是从几号换过来的——保留边界游戏的张力。
        """
        p = next((x for x in state.players if x.id == pid), None)
        if not p:
            return
        role_cn = self._ROLE_CN.get(p.underlying_role.value, p.underlying_role.value)
        # 公屏只播「谁倒牌 + 身份」，不暴露篡改机制 / 谁干的 / 换座去向
        self.room.emit({"type": "system",
                        "text": f"🌙 {p.display_name} 倒牌，身份：{role_cn}。"})
        # 被淘汰者若是真人 → 仅其本人收到私密出局通知（措辞中性，不重复泄漏）
        if pid in self.room.human_ids:
            self.room.emit_to(pid, {"type": "night_private", "role": "victim",
                                    "text": "💀 你在昨夜倒牌出局。"})

    def _record(self, seat: int, text: str):
        """记录某座位的发言，供 AI 篡改成功后模仿其语境。"""
        if text:
            self.speech_log.setdefault(seat, []).append(text)

    def _phase_banner(self, state):
        phase_changed = state.phase != self._last_phase
        if phase_changed:
            # 夜晚结束 → 天亮：揭示「昨夜（夜晚阶段）」发生的出局，并公布真身
            if self._last_phase == Phase.NIGHT and state.phase == Phase.DAY_STATEMENT:
                prev = self._night_alive
                now = {p.id for p in state.players if p.is_alive}
                for pid in sorted(prev - now):
                    self._announce_death(state, pid)
            # 测谎台结束 → 进入夜晚 / 终局：揭示「白天（投票 + 测谎）」造成的出局，并公布真身
            if self._last_phase == Phase.DAY_LYNCH and state.phase in (Phase.NIGHT, Phase.END):
                prev = self._day_alive
                now = {p.id for p in state.players if p.is_alive}
                for pid in sorted(prev - now):
                    self._announce_death(state, pid)
            # 进入夜晚：记录存活快照（用于天亮比对「昨夜谁倒牌」）
            if state.phase == Phase.NIGHT:
                self._night_alive = {p.id for p in state.players if p.is_alive}
            # 进入白天：记录存活快照（用于夜晚前比对「白天谁被淘汰」）
            if state.phase == Phase.DAY_STATEMENT:
                self._day_alive = {p.id for p in state.players if p.is_alive}
            self._last_phase = state.phase
            labels = {
                Phase.INTRO: "阶段 · 前置自我介绍",
                Phase.NIGHT: "🌙 夜晚降临",
                Phase.DAY_STATEMENT: "☀️ 白天 · 结构化陈述",
                Phase.DAY_QA: "☀️ 白天 · 随机快问快答",
                Phase.DAY_COLLAB: "☀️ 白天 · 协作任务",
                Phase.DAY_VOTE: "☀️ 白天 · 带理由投票",
                Phase.DAY_LYNCH: "⚖️ 测谎台",
                Phase.END: "🏁 终局结算",
            }
            self.room.emit({"type": "phase", "label": labels.get(state.phase, str(state.phase))})
        self.room.emit(self.room.snapshot(state))

    def _ctrl(self, player: Player):
        # 真人优先：被真人控制的席位（潜伏者/人类）一律走输入桥接，绝不被 AI agent 抢走
        if player.id in self.room.human_ids:
            return "human"
        if player.is_ai:
            return self.agents.get(player.id, self.bots)
        return self.bots

    # ---- 8 个接口 ----
    def intro(self, player, state):
        self._phase_banner(state)
        ctrl = self._ctrl(player)
        if ctrl == "human":
            # 真人也能自己打字做自我介绍（演戏从第一句开始）
            text = self.room.ask_human(player.id, {
                "action": "intro",
                "prompt": "做个自我介绍（一两句，口语、像真人，别太机械）：",
                "timeout": 30,
            }) or f"我是{player.display_name}，来凑个热闹。"
        else:
            text = ctrl.intro(player, state)
            self._ai_think("intro")   # AI / bot 也需"思考"，不能秒发
        self._record(player.id, text)
        self.room.emit({"type": "speech", "seat": player.id, "name": player.display_name,
                        "text": text, "phase": "intro"})
        return text

    def night_tamper(self, player, state):
        self._phase_banner(state)
        ctrl = self._ctrl(player)
        if ctrl == "human":
            return None  # 人类（含潜伏者）夜晚不发动篡改
        tgt = ctrl.night_tamper(player, state)
        # 篡改行动绝不进入公屏（不暴露从几号换过来）。但篡改成功的 AI 要"接管"被换掉玩家：
        # 把对方历史发言注入该 AI，让它在后续对话里延续其语境、模仿其口吻（边界欺骗的精髓）。
        if tgt is not None:
            victim = next((p for p in state.players if p.id == tgt), None)
            if victim is not None:
                lines = self.speech_log.get(tgt, [])
                ctx = (f"座位{tgt + 1}（{victim.display_name}）此前发言：\n"
                       + ("\n".join(lines) if lines else "（无记录）"))
                player.mimic_target = tgt
                player.inherited_context = ctx
        return tgt

    def day_statement(self, player, state):
        self._phase_banner(state)
        ctrl = self._ctrl(player)
        if ctrl == "human":
            text = self.room.ask_human(player.id, {
                "action": "statement",
                "prompt": "分析一下局势（谁可疑、为什么），用两三句口语说：",
                "timeout": 45,
            }) or "我先听听大家怎么说。"
        else:
            text = ctrl.day_statement(player, state)
            self._ai_think("day_statement")
        self._record(player.id, text)
        self.room.emit({"type": "speech", "seat": player.id, "name": player.display_name,
                        "text": text, "phase": "day_statement"})
        return text

    def vote(self, player, state):
        self._phase_banner(state)
        ctrl = self._ctrl(player)
        cands = [{"id": p.id, "name": p.display_name}
                 for p in state.players if p.is_alive and p.id != player.id]
        if ctrl == "human":
            val = self.room.ask_human(player.id, {
                "action": "vote", "prompt": "你要投票推谁上测谎台？",
                "options": cands, "timeout": 30})
            tgt = int(val) if val is not None else player.id
        else:
            tgt = ctrl.vote(player, state)
            self._ai_think("vote")
        self.room.emit({"type": "vote", "seat": player.id, "name": player.display_name, "target": tgt})
        return tgt

    def qa_answer(self, player, question, state):
        self._phase_banner(state)
        ctrl = self._ctrl(player)
        if ctrl == "human":
            ans = self.room.ask_human(player.id, {
                "action": "qa", "prompt": f"快问快答：{question}", "timeout": 20}) or "呃，不太记得了。"
        else:
            ans = ctrl.qa_answer(player, question, state)
            self._ai_think("qa")
        self._record(player.id, f"Q: {question} A: {ans}")
        self.room.emit({"type": "qa", "seat": player.id, "name": player.display_name,
                        "question": question, "answer": ans})
        return ans

    def lie_detector_answers(self, player, questions, state):
        self._phase_banner(state)
        ctrl = self._ctrl(player)
        if ctrl == "human":
            ans = []
            for q in questions:
                a = self.room.ask_human(player.id, {
                    "action": "qa", "prompt": f"测谎快答：{q}", "timeout": 20}) or "这个我不太确定。"
                ans.append(a)
        else:
            ans = ctrl.lie_detector_answers(player, questions, state)
            self._ai_think("lie")
        self._record(player.id, "测谎：" + " / ".join(ans))
        self.room.emit({"type": "lie", "seat": player.id, "name": player.display_name,
                        "answers": ans})
        return ans

    def lynch_vote(self, player, nominee, state):
        self._phase_banner(state)
        ctrl = self._ctrl(player)
        nom_name = next((p.display_name for p in state.players if p.id == nominee), f"P{nominee}")
        if ctrl == "human":
            val = self.room.ask_human(player.id, {
                "action": "lynch", "prompt": f"是否淘汰 {nom_name}？",
                "options": [{"id": "yes", "name": "淘汰"}, {"id": "no", "name": "保住"}],
                "timeout": 15})
            dec = (val == "yes")
        else:
            dec = ctrl.lynch_vote(player, nominee, state)
            self._ai_think("lynch")
        self.room.emit({"type": "lynch", "seat": player.id, "name": player.display_name,
                        "nominee": nominee, "decision": dec})
        return dec

    def ambush(self, latent_player, state):
        # 潜伏者若是真人 → 走 30 秒绝杀抉择（前端倒计时）；否则随机 bot
        if latent_player.id in self.room.human_ids:
            self.room.emit({"type": "ambush_window", "seat": latent_player.id,
                            "name": latent_player.display_name, "seconds": 30})
            val = self.room.ask_human(latent_player.id, {
                "action": "ambush",
                "prompt": "绝杀窗口！场上只剩你和 1 名真 AI。是否扣下扳机绝杀？",
                "options": [{"id": "yes", "name": "绝杀（双胜）"}, {"id": "no", "name": "仁慈（不绝杀）"}],
                "countdown": 30, "timeout": 30})
            return (val == "yes")
        return self.bots.ambush(latent_player, state)


# ============================================================
# 角色分配：让真实客户端稳占「潜伏者 + 普通人类」席位，
# AI 只落在无人控制的空席位上。这样真人一定能收到输入请求（可打字演戏），
# 且「你扮演潜伏者」的提示为真。彻底修掉"座位0恰好是AI→完全不能输入"的 bug。
# ============================================================
def setup_roles(players: list, real_seats: list, personas: list):
    by_id = {p.id: p for p in players}
    controlled = [i for i in range(8) if i in set(real_seats)]
    uncontrolled = [i for i in range(8) if i not in set(real_seats)]
    # 角色包：控制席位先拿 1 潜伏 + 人类；非控制席位拿 2 AI + 剩余人类
    ctrl_roles = [Role.LATENT] + [Role.HUMAN] * (len(controlled) - 1)
    unc_roles = [Role.REAL_AI] * 2 + [Role.HUMAN] * (len(uncontrolled) - 2)
    role_map = dict(zip(controlled + uncontrolled, ctrl_roles + unc_roles))
    # 非控制席位里的 2 个 AI 分配人格（按座位顺序）
    ai_ids = [i for i in uncontrolled if role_map[i] == Role.REAL_AI]
    for idx, pid in enumerate(ai_ids):
        by_id[pid].underlying_role = Role.REAL_AI
        by_id[pid].is_ai = True
        by_id[pid].model_name = personas[idx].display_name
    for pid in controlled:
        by_id[pid].underlying_role = role_map[pid]
        by_id[pid].is_ai = False
        by_id[pid].model_name = None
    for pid in uncontrolled:
        if role_map[pid] == Role.HUMAN:
            by_id[pid].underlying_role = Role.HUMAN
            by_id[pid].is_ai = False
            by_id[pid].model_name = None
    return set(controlled)


# ============================================================
# 游戏线程：跑引擎整局，结束后跑复盘飞轮
# ============================================================
def run_game_thread(room: Room, persona_clients: dict, store, personas: list):
    rng = random.Random()
    players = GameEngine.build_players(rng=rng, ai_personas=personas)

    real_seats = list(room.clients.keys())
    room.human_ids = setup_roles(players, real_seats, personas)

    # Phase 4：每个真 AI 席位配一个对应人格的 Agent → 模型同场
    agents = {}
    for p in players:
        if p.is_ai:
            persona = next(pe for pe in personas if pe.display_name == p.model_name)
            agents[p.id] = LLMAgentHandlers(
                persona_clients[persona.key], store, persona=persona,
                rng=rng, random_fallback=RandomHandlers(rng=rng))

    handlers = WSHandlers(room, agents, RandomHandlers(rng=rng))
    room.engine = GameEngine(players, handlers, rng=rng)

    latent_seat = next(p.id for p in players if p.underlying_role == Role.LATENT)
    your_role = "latent" if (real_seats and real_seats[0] == latent_seat) else "human"
    if your_role == "latent":
        note = ("你（真人）在本局是「潜伏者」——一个混在人群里的真实人类，不是 AI、也无需扮演 AI。"
                "你的玩法是用最自然的发言做双向欺骗：让其他人类以为你就是他们的一员；"
                "同时让那 2 个真 AI 以为你也是它们的一员。"
                "轮到你行动时，下方输入框会弹出，直接打字即可，超时自动提交默认。"
                "活到场上只剩你和 1 名真 AI 时，将触发 30 秒绝杀抉择（绝杀=双胜，仁慈=放它一马）。")
    else:
        note = ("你（真人）在本局是普通人类。你的目标是在讨论与投票中找出那 2 个真 AI 并淘汰它们。"
                "轮到你行动时，下方输入框会弹出，直接打字即可，超时自动提交默认。")
    room.emit({"type": "game_start",
                "your_seat": real_seats[0] if real_seats else None,
                "your_role": your_role,
                "human_seats": sorted(room.human_ids),
                "ai_models": [pe.display_name for pe in personas],
                "note": note})

    scores = room.engine.run()

    # 复盘飞轮：把教训写回经验库（用无人格 coach，避免污染经验库风格）
    try:
        from llm_client import MockLLMClient as _Mock
        coach = _Mock()
        lessons = review_game(room.engine.state, coach, store, source_game=None)
        room.emit({"type": "flywheel", "added": len(lessons),
                   "store_size": len(store)})
    except Exception as e:  # 飞轮失败不影响结算
        room.emit({"type": "flywheel", "error": str(e)})

    # 终局广播：胜方 + 双榜积分 + 全员翻牌（AI 玩家附上其人格模型名，供赛后揭示）
    reveal = [{"id": p.id, "name": p.display_name, "role": p.underlying_role.value,
               "alive": p.is_alive,
               "model": p.model_name if p.is_ai else None} for p in players]
    room.emit({"type": "gameover", "winners": scores["winners"],
               "ai_scores": scores["ai_scores"], "human_scores": scores["human_scores"],
               "reveal": reveal})


# ============================================================
# WebSocket 服务
# ============================================================
rooms: dict[str, Room] = {}
rooms_lock = threading.Lock()


async def ws_handler(websocket):
    room_id = "main"
    with rooms_lock:
        room = rooms.get(room_id)
        if room is None:
            room = Room()
            room.loop = asyncio.get_event_loop()
            rooms[room_id] = room

    # 分配座位（按加入顺序；最多 8 人，超出为旁观）
    seat = None
    for cand in range(8):
        if cand not in room.clients:
            seat = cand
            break
    if seat is None:
        await websocket.send(json.dumps({"type": "info", "msg": "房间已满，您为旁观者。"}))
        async for _ in websocket:
            pass
        return

    room.clients[seat] = websocket
    await websocket.send(json.dumps({"type": "welcome", "seat": seat,
                                     "msg": "已加入房间。请在左侧填写昵称并点击「开始游戏」。",
                                     "disclose": "本局混有 2 名由 AI 实时生成的玩家，其发言由 AI 生成。"}))
    room.emit(room.snapshot(room.engine.state) if room.engine else {"type": "state",
             "phase": "lobby", "round": 0, "players": [{"id": s, "name": f"座位{s+1}", "alive": True} for s in room.clients]})

    try:
        async for raw in websocket:
            msg = json.loads(raw)
            t = msg.get("type")
            if t == "start":
                # 重开支持：若房间已在进行中（如「再来一局」刷新后），丢弃旧房间建新的，
                # 避免 started 卡死导致新局无法开始 / 真人收不到输入。
                if room.started:
                    new_room = Room()
                    new_room.loop = asyncio.get_event_loop()
                    new_room.clients[seat] = websocket
                    with rooms_lock:
                        rooms["main"] = new_room
                    room = new_room
                room.started = True
                # Phase 4：随机抽 2 个不同人格组成"模型比赛"
                personas = pick_two(rng=random.Random())
                persona_clients = {
                    pe.key: MockLLMClient(persona=pe, rng=random.Random())
                    for pe in personas
                }
                store = ExperienceStore(os.path.join(HERE, "experience.jsonl"))
                threading.Thread(target=run_game_thread,
                                 args=(room, persona_clients, store, personas),
                                 daemon=True).start()
            elif t == "response":
                seat_r = msg.get("seat")
                if seat_r in room.human_ids:
                    room.deliver(seat_r, msg.get("value"))
            elif t == "chat":
                room.emit({"type": "chat", "seat": seat,
                           "name": msg.get("name", f"座位{seat}"), "text": msg.get("text", "")})
    finally:
        room.clients.pop(seat, None)


# ============================================================
# 静态页面服务（HTTP，仅返回 index.html）
# ============================================================
class HTTPHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if urlparse(self.path).path in ("/", "/index.html"):
            try:
                with open(os.path.join(HERE, "index.html"), "r", encoding="utf-8") as f:
                    body = f.read().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            except FileNotFoundError:
                pass
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args):
        pass


def main():
    # HTTP 线程
    httpd = ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), HTTPHandler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    print(f"🌐 页面已启动： http://localhost:{HTTP_PORT}")
    print(f"🔌 游戏通道：   ws://localhost:{WS_PORT}")

    # WebSocket 服务（asyncio）
    async def _serve():
        async with websockets.serve(ws_handler, "0.0.0.0", WS_PORT, ping_interval=30):
            await asyncio.Future()  # 永久运行

    try:
        asyncio.run(_serve())
    except KeyboardInterrupt:
        print("\n已停止。")


if __name__ == "__main__":
    main()
