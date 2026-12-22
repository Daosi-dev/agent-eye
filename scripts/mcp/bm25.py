"""Pure-stdlib Okapi BM25 lexical index for lazy MCP tool discovery."""

from __future__ import annotations

import math
import re
from typing import Any

from .tools import CORE_TOOL_SPECS, DEFAULT_MAX_SEARCH_RESULTS, MAX_SEARCH_RESULTS, MIN_SEARCH_RESULTS, ToolSpec

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_CAMEL_RE = re.compile(r"([a-z0-9])([A-Z])")


def _tokenize(text: str) -> list[str]:
    if not text:
        return []
    return [tok.lower() for tok in _TOKEN_RE.findall(_CAMEL_RE.sub(r"\1 \2", str(text)))]


def _extract_schema_text(schema: dict[str, Any]) -> str:
    parts: list[str] = []
    props = schema.get("properties")
    if isinstance(props, dict):
        for prop_name, prop_def in props.items():
            parts.append(str(prop_name))
            if isinstance(prop_def, dict):
                if desc := prop_def.get("description"):
                    parts.append(str(desc))
                if isinstance(enum_vals := prop_def.get("enum"), list):
                    parts.extend(str(v) for v in enum_vals)
    return " ".join(parts)


class _BM25Index:
    """Pure-stdlib Okapi BM25 lexical index over Agent-Eye tool specs."""

    def __init__(self, tools: tuple[ToolSpec, ...], *, k1: float = 1.5, b: float = 0.75) -> None:
        self._k1 = float(k1)
        self._b = float(b)
        self._tools = list(tools)
        self._doc_freqs: list[dict[str, int]] = []
        self._doc_lens: list[int] = []
        self._df: dict[str, int] = {}

        for spec in self._tools:
            # Weight name/summary higher than description and schema tokens.
            tokens = (
                _tokenize(spec.name) * 3
                + _tokenize(spec.summary) * 2
                + _tokenize(spec.description)
                + _tokenize(_extract_schema_text(spec.input_schema))
            )
            tf: dict[str, int] = {}
            for tok in tokens:
                tf[tok] = tf.get(tok, 0) + 1
            for tok in tf:
                self._df[tok] = self._df.get(tok, 0) + 1
            self._doc_freqs.append(tf)
            self._doc_lens.append(len(tokens))

        self._n_docs = len(self._tools)
        self._avgdl = max(sum(self._doc_lens) / self._n_docs, 1.0) if self._n_docs else 1.0

    def search(self, query: str, max_results: int = DEFAULT_MAX_SEARCH_RESULTS) -> list[tuple[ToolSpec, float]]:
        q_tokens = _tokenize(query)
        if not q_tokens or self._n_docs == 0:
            return []
        limit = max(MIN_SEARCH_RESULTS, min(MAX_SEARCH_RESULTS, int(max_results)))
        unique_q = list(dict.fromkeys(q_tokens))
        scored: list[tuple[float, int, ToolSpec]] = []

        for idx, spec in enumerate(self._tools):
            tf, dl, score = self._doc_freqs[idx], self._doc_lens[idx], 0.0
            for term in unique_q:
                freq = tf.get(term, 0)
                if freq <= 0:
                    continue
                df = self._df.get(term, 0)
                idf = math.log((self._n_docs - df + 0.5) / (df + 0.5) + 1.0)
                denom = freq + self._k1 * (1.0 - self._b + self._b * (dl / self._avgdl))
                score += idf * ((freq * (self._k1 + 1.0)) / max(denom, 1e-9))
            if score > 0.0:
                scored.append((score, -idx, spec))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [(spec, round(score, 4)) for score, _, spec in scored[:limit]]


_GLOBAL_BM25 = _BM25Index(CORE_TOOL_SPECS)
