"""
experience.py · 经验库（Phase 3 的 RAG 检索源）

把每局复盘提炼的"策略教训"存起来；AI 开局时按当前局面检索最相关的几条，
注入系统提示词 —— 这就是 RAG（检索增强生成）+ 长期记忆。

检索：离线 TF-IDF 余弦（稀疏检索）。无需 embedding 服务即可跑。
升级方向：换成 dense embedding（如 bge / OpenAI embeddings）做语义检索，
          检索质量会更高，但本文件接口不变（query 返回同样结构）。

存储：experience_store.jsonl（一行一条），进程内建索引。
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

_CJK = re.compile(r"[一-鿿]")
_ASCII = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    """轻量分词：英文/数字词 + 中文单字 + 中文二元（兼顾中英文匹配）。"""
    text = (text or "").lower()
    toks = _ASCII.findall(text)
    cjk = "".join(_CJK.findall(text))
    toks += list(cjk)
    toks += [cjk[i:i + 2] for i in range(len(cjk) - 1)]  # 中文二元组
    return toks


class ExperienceStore:
    def __init__(self, path: str = "experience_store.jsonl"):
        self.path = Path(path)
        self.entries: list[dict] = []
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    self.entries.append(json.loads(line))
        self._build_index()

    def __len__(self) -> int:
        return len(self.entries)

    # ---- 写 ----
    def add(self, situation: str, lesson: str, tags: list | None = None,
            source_game: int | None = None) -> dict:
        e = {
            "id": len(self.entries) + 1,
            "situation": situation,
            "lesson": lesson,
            "tags": tags or [],
            "source_game": source_game,
        }
        self.entries.append(e)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
        self._build_index()
        return e

    # ---- 索引 ----
    def _build_index(self):
        docs = [(e["situation"] + " " + e["lesson"] + " " + " ".join(e["tags"]))
                for e in self.entries]
        n = len(docs)
        df: dict[str, int] = {}
        for d in docs:
            for t in set(tokenize(d)):
                df[t] = df.get(t, 0) + 1
        self.idf = {t: math.log((n + 1) / (c + 1)) + 1 for t, c in df.items()}
        self.doc_vecs = []
        for d in docs:
            tf: dict[str, int] = {}
            for t in tokenize(d):
                tf[t] = tf.get(t, 0) + 1
            vec = {t: (1 + math.log(v)) * self.idf[t] for t, v in tf.items()}
            self.doc_vecs.append(self._norm(vec))

    @staticmethod
    def _norm(v: dict) -> dict:
        s = math.sqrt(sum(x * x for x in v.values()))
        return {k: val / s for k, val in v.items()} if s else v

    # ---- 读：检索 Top-K ----
    def query(self, text: str, k: int = 3) -> list[str]:
        if not self.entries:
            return []
        q_tf: dict[str, int] = {}
        for t in tokenize(text):
            q_tf[t] = q_tf.get(t, 0) + 1
        qv = self._norm({t: (1 + math.log(c)) * self.idf.get(t, 0)
                         for t, c in q_tf.items()})
        scored = []
        for i, dv in enumerate(self.doc_vecs):
            dot = sum(qv[t] * dv.get(t, 0) for t in qv)
            scored.append((dot, i))
        scored.sort(reverse=True)
        return [self.entries[i]["lesson"] for _, i in scored[:k] if _ > 0]
