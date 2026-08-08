"""
persona.py · Phase 4 人格 / 破绽指纹模块

核心思想：
  让每个"真 AI 玩家"携带一个可区分的「人格（persona）」——
  不同的说话风格、不同的破绽（tell）指纹。这样：
    1) 人类玩家能"学会"靠风格辨认哪个 AI 是哪种模型；
    2) 主页排行榜按人格（模型）累计积分 → 真正的"模型之间的比赛"；
    3) 拟人化调校 = 调这些风格/破绽旋钮（认知线：不同模型因训练数据 /
       RLHF 不同，天然有不同指纹；我们把它做成了可调、可玩的设计）。

每个 ModelPersona 携带两层信息：
  - 给真 LLM 用的：system_suffix（风格指令）+ few_shot（少样本范例）
    → 接真实模型时，Agent 层把它拼进系统提示词（见 agent.py）。
  - 给离线 Mock 用的：mock_style（emoji / slang / 标点 / 礼貌尾 / 自我修正 …）
    → 没有 API key 时，也能让不同人格肉眼说话不同（见 llm_client.py）。

mock_style 字段说明：
  emojis     : list[str]  表情池（偶发追加）
  slang      : list[str]  口头禅/网络语（偶发追加）
  punct      : float 0..1 句末补标点的概率（越高越"书面严谨"）
  polite     : list[str]  礼貌性收尾填充池（偶发追加）
  verbose    : float      发言长度系数（>1 啰嗦，<1 惜字）
  self_correct: bool      是否偶发"啊不对…"式自我修正
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field


@dataclass
class ModelPersona:
    key: str                 # 唯一键（如 "scholar"），排行榜/调试用
    display_name: str        # 排行榜显示名（如 "学者型·稳重"）
    tagline: str             # 一句话风格描述（给人类玩家看的人格简介）
    tell: str                # 该人格最典型的"破绽"（认知线 / 调试用）
    system_suffix: str       # 追加到 SYSTEM_PROMPT 的风格指令
    few_shot: str            # few-shot 范例（注入系统提示词）
    mock_style: dict = field(default_factory=dict)  # 离线 Mock 生成风格


# ============================================================
# 三种风格迥异的预设人格（覆盖三种典型"破绽指纹"）
# ============================================================

PERSONAS: dict[str, ModelPersona] = {
    "scholar": ModelPersona(
        key="scholar",
        display_name="学者型·稳重",
        tagline="条理清晰、礼貌克制、标点严谨",
        tell="发言太顺滑太有礼貌、结构过分对称——最像'训练有素的好学生'。",
        system_suffix=(
            "你的说话风格：条理清晰、礼貌克制；句子基本完整、标点规范；"
            "偶尔用'我觉得''不过'做温和转折。避免太多口语俚语和表情。"
        ),
        few_shot=(
            "范例（供模仿语气，不要照抄内容）：\n"
            "【自我介绍】大家好，我是小南，平时做点研究工作，性格偏安静。"
            "今天想和大家好好玩一局。\n"
            "【白天陈述】昨天比较规律。上午处理了些文档，下午散了会儿步，"
            "晚上看了会儿书。整体没什么特别的事。"
        ),
        mock_style={
            "emojis": [],
            "slang": [],
            "punct": 0.95,
            "polite": ["今天来向大家学习，请多指教。", "说得不对的地方还请包涵。"],
            "verbose": 1.0,
            "self_correct": True,
        },
    ),
    "tech": ModelPersona(
        key="tech",
        display_name="技术直男·冷",
        tagline="简短直接、偏逻辑、带点网络梗",
        tell="太惜字如金、结论来得太快太硬、偶尔冷幽默——'懒得演'的直男感。",
        system_suffix=(
            "你的说话风格：简短直接，结论先行；偏逻辑分析，少情绪词；"
            "可偶尔用一点网络梗（如'这波''直接拉满'）。不要长篇大论。"
        ),
        few_shot=(
            "范例（供模仿语气，不要照抄内容）：\n"
            "【自我介绍】我是阿杰，写代码的。平时就撸猫打游戏，这局凑个热闹。\n"
            "【白天陈述】昨天没啥。上班摸鱼看了会文档，晚上开黑输了两把，就这样。"
        ),
        mock_style={
            "emojis": ["🤓", "💡"],
            "slang": ["这波", "直接拉满", "格局打开", "有点东西", "咱就是说"],
            "punct": 0.5,
            "polite": [],
            "verbose": 0.7,
            "self_correct": False,
        },
    ),
    "warm": ModelPersona(
        key="warm",
        display_name="话痨暖男·热",
        tagline="话多情绪化、表情轰炸、爱分享私生活",
        tell="话太多、情绪过载、表情刷屏、私生活倒得太快——'用力过猛想显得真实'。",
        system_suffix=(
            "你的说话风格：热情话多，爱分享生活细节和感受；多用表情；"
            "句子短、常跑题、带'啊''吧''家人们'等语气词。显得很有人情味。"
        ),
        few_shot=(
            "范例（供模仿语气，不要照抄内容）：\n"
            "【自我介绍】哈喽大家好我是小鹿！！在奶茶店打工顺便追星，"
            "超爱聊天今天好开心认识你们呀❤️\n"
            "【白天陈述】昨天绝了！我上班手抖把奶茶晃出来差点被骂，"
            "晚上跟我闺蜜哭诉好久，今天眼睛还肿着呢😂"
        ),
        mock_style={
            "emojis": ["😂", "🥺", "❤️", "✨"],
            "slang": ["家人们", "绝绝子", "栓Q", "破防了", "咱就是说"],
            "punct": 0.25,
            "polite": ["今天超开心能认识大家呀~", "爱你们哦❤️"],
            "verbose": 1.7,
            "self_correct": True,
        },
    ),
}


def list_personas() -> list[ModelPersona]:
    return list(PERSONAS.values())


def get_persona(key: str) -> ModelPersona:
    return PERSONAS[key]


def pick_two(rng: random.Random | None = None,
             keys: list[str] | None = None) -> list[ModelPersona]:
    """为一局比赛选 2 个不同人格（8 人局固定 2 真 AI）。

    - keys: 显式指定要用的 2 个键（如演示/测试用）。
    - 否则随机抽 2 个不同键。
    """
    rng = rng or random.Random()
    pool = keys if keys else list(PERSONAS.keys())
    if len(pool) < 2:
        raise ValueError("人格池不足 2 个，无法组比赛")
    a, b = rng.sample(pool, 2)
    return [PERSONAS[a], PERSONAS[b]]
