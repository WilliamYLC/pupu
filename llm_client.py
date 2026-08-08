"""
llm_client.py · Phase 3 可插拔 LLM 客户端

两种实现：
  - OpenAICompatClient：调用任意 OpenAI 兼容的 /v1/chat/completions 接口
    （DeepSeek / OpenAI / 文心 / 本地 Ollama 等都行，只改 base_url 与 key）。
    配置走环境变量：LLM_API_KEY / LLM_BASE_URL / LLM_MODEL。
  - MockLLMClient：离线可用，本地启发式生成。没有 API key 时演示完整
    Agent 流水线（Agent 层 + 经验库 RAG + 复盘飞轮）。

这是 Agent 层的"肌肉"——所有"思考"最终都落到 client.chat(system, user)。
换真 LLM 时，Agent 层代码一行都不用改，只换这个 client。
"""

from __future__ import annotations

import json
import os
import random
import re
import urllib.error
import urllib.request


class LLMClient:
    """统一接口：给 system + user，返回模型文本。"""

    def chat(self, system: str, user: str, **kwargs) -> str:
        raise NotImplementedError


class OpenAICompatClient(LLMClient):
    """OpenAI 兼容 endpoint。用标准库 urllib，无第三方依赖。"""

    def __init__(self, api_key=None, base_url=None, model=None, timeout=60):
        self.api_key = api_key or os.environ.get("LLM_API_KEY", "")
        self.base_url = (base_url or os.environ.get("LLM_BASE_URL",
                                                     "https://api.openai.com/v1")).rstrip("/")
        self.model = model or os.environ.get("LLM_MODEL", "gpt-4o-mini")
        self.timeout = timeout
        if not self.api_key:
            raise RuntimeError("未设置 LLM_API_KEY / 环境变量，无法用真实 LLM，请改用 MockLLMClient。")

    def chat(self, system: str, user: str, **kwargs) -> str:
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": kwargs.get("temperature", 0.9),
            "max_tokens": kwargs.get("max_tokens", 400),
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.api_key}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"]
        except urllib.error.URLError as e:
            raise RuntimeError(f"LLM 调用失败: {e}")


class MockLLMClient(LLMClient):
    """离线启发式生成器：按 user 里的【任务】标签产出像人话的回复。

    目的：在没有 API key 时，把 'Agent 流水线 + 经验库 RAG + 复盘飞轮'
    完整跑通，证明架构成立。接真实 LLM 时无需改 Agent 层代码。

    关键设计：Mock 也遵守 Agent 层约定的'结构化输出格式'
    （VOTE:<id> / TAMPER:<id> / DECISION:Yes|No），这样解析逻辑
    在 Mock 与真 LLM 之间完全一致。

    Phase 4 增强：构造时传入 persona（ModelPersona），离线 Mock 也会按
    该人格的 mock_style 打扮发言（emoji / slang / 标点 / 礼貌尾 / 自我修正），
    让"模型之间的比赛"在没 key 时也能肉眼区分。persona=None 时退化为旧行为。
    """

    PERSONAS = [
        "哈喽我是{name}，杭州做电商的，养了只胖橘叫墩墩😂 周末基本宅着打游戏",
        "大家好我是{name}，北京程序员，平时就写写代码遛遛狗，今天来凑个热闹",
        "我是{name}，刚毕业做设计，社恐但想多交交朋友，这局多担待哈",
        "hi 我是{name}，在深圳上班，通勤两小时累死了，晚上就靠这种游戏续命",
    ]
    CASUAL = [
        "昨天也就那样吧。上午俩会开着人都麻了，下午溜去喝了杯冰美式，晚上回家撸猫。",
        "其实我昨天没干啥，躺平追了部剧，中间外卖还送错了，烦。",
        "昨天加班到九点，回家倒头就睡，今天脑袋还嗡嗡的。",
        "昨天带娃去公园了，累但挺开心，就是太阳晒得我脸疼。",
    ]
    QA = [
        "呃，豆浆油条，太常规了但你问了我就说。",
        "猫啊，我那只橘猫，叫墩墩，胖得下不去桌。",
        "昨晚十一点多睡的，失眠老毛病了。",
        "屏保是我家狗，柯基，屁股特别圆那种。",
    ]
    LIE = ["真的啊我没骗你。", "你这问题也太刁了哈哈。", "我发誓我说的是真的。"]

    # 自由文本任务（可打扮）；其余为结构化/复盘任务（不破坏格式）
    SPEECH_TASKS = ("自我介绍", "白天陈述", "快问快答", "测谎作答")

    def __init__(self, rng: random.Random | None = None, persona=None):
        self.rng = rng or random.Random(2026)
        self.persona = persona  # ModelPersona | None

    @staticmethod
    def _task(user: str) -> str:
        m = re.search(r"【任务:\s*(.+?)】", user)
        return m.group(1) if m else ""

    @staticmethod
    def _cands(user: str) -> list:
        # 解析 "候选(目标)(id|名字): 3|P3, 4|P4"
        m = re.search(r"候选.*?:\s*([0-9]+\|[^\n,]+)", user)
        if not m:
            return []
        return re.findall(r"(\d+)\|", user)

    def _dress(self, text: str, style: dict) -> str:
        """按人格 mock_style 给自由文本'化妆'——这就是拟人化调校的离线体现。"""
        if not text:
            return text
        rng = self.rng
        # 自我修正：偶发犹豫前缀
        if style.get("self_correct") and rng.random() < 0.3:
            text = rng.choice(["那个…", "呃，", "啊不对，"]) + text
        # 网络语 / 表情 / 礼貌尾：偶发追加在句末
        if style.get("slang") and rng.random() < 0.5:
            text = text + rng.choice(style["slang"])
        if style.get("emojis") and rng.random() < 0.6:
            text = text + rng.choice(style["emojis"])
        if style.get("polite") and rng.random() < 0.4:
            text = text + rng.choice(style["polite"])
        # 标点：按概率补句号（高=punct 的模型更书面严谨）
        if not text[-1] in ".。?？!！…":
            if rng.random() < style.get("punct", 0.8):
                text += "。"
        return text

    def _generate(self, task: str, user: str) -> str:
        """返回'未化妆'的基础文本（结构化任务保持可解析格式）。"""
        if task == "自我介绍":
            name = re.search(r"(\w+)（你）", user)
            nm = name.group(1) if name else "我"
            return self.rng.choice(self.PERSONAS).format(name=nm)
        if task == "白天陈述":
            base = self.rng.choice(self.CASUAL)
            v = (self.persona.mock_style.get("verbose", 1.0)
                 if self.persona else 1.0)
            if v > 1.3:
                base = base + self.rng.choice(self.CASUAL)
            elif v < 0.8:
                base = base[:max(4, len(base) // 2)]
            return base
        if task == "快问快答":
            return self.rng.choice(self.QA)
        if task == "测谎作答":
            return "\n".join(self.rng.choice(self.LIE)
                             for _ in range(user.count("Q") or 3))
        if task == "夜晚篡改":
            cands = [int(x) for x in self._cands(user)]
            if not cands or self.rng.random() < 0.25:
                return "TAMPER:NONE"
            return f"TAMPER:{self.rng.choice(cands)}"
        if task == "投票":
            cands = [int(x) for x in self._cands(user)]
            if not cands:
                return "VOTE:NONE 理由:没啥头绪"
            t = self.rng.choice(cands)
            return f"VOTE:{t} 理由:这人发言太顺、感觉不太像真人，先投他探探。"
        if task == "测谎表决":
            return "DECISION:Yes" if self.rng.random() < 0.5 else "DECISION:No"
        if task == "绝杀决策":
            return "DECISION:Yes" if self.rng.random() < 0.7 else "DECISION:No"
        if task == "复盘":
            if "被识破" in user:
                return "被投时发言太工整顺滑，下次多留半句和口语犹豫更自然。"
            return "保持低调、少主动带节奏，更容易活到终局不被盯上。"
        return "（Mock 未知任务，占位回复）"

    def chat(self, system: str, user: str, **kwargs) -> str:
        task = self._task(user)
        base = self._generate(task, user)
        # 无人格 → 旧行为（向后兼容 simulate.py / Phase 3）
        if self.persona is None:
            return base
        # 自由文本任务才化妆；结构化 / 复盘任务保持原样（避免破坏解析 / 污染经验库）
        if task in self.SPEECH_TASKS:
            if task == "测谎作答":
                return "\n".join(self._dress(l, self.persona.mock_style)
                                 for l in base.splitlines())
            return self._dress(base, self.persona.mock_style)
        if task == "投票" and self.persona.mock_style.get("emojis"):
            if self.rng.random() < 0.5:
                return base + self.rng.choice(self.persona.mock_style["emojis"])
        return base
