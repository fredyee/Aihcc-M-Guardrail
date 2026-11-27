"""JSONL audit log.

Responsibilities:
  - Land every verdict as one JSONL line (exportable, replayable line by line,
    ready to hand to a regulator or a court).
  - Add provenance: input_hash (SHA-256 of the input sentence, not the full text,
    so no sensitive raw text is stored).
  - Layered auditing: by default log structured fields + matched rules + versions
    + a source-status summary + an input *summary* -- never the raw sensitive
    context. The hash is for correlation, not reconstruction (short/low-entropy
    text can be dictionary-reversed, so we don't promise full reproducibility
    from it).

Design constraints:
  - Stdlib only (json / hashlib), zero dependencies, runs offline.
  - Writes are append-only, one record per line; this layer does not touch the
    pipeline or schema.
  - The hash is computed here, in the audit layer, leaving the pipeline's
    provenance structure untouched.

Privacy: by default log input_hash + input_snippet (a truncated summary), never
the full text. If a customer genuinely needs to reproduce the original, use
customer-side encrypted retention (this skeleton doesn't implement encryption; it
only leaves a config seam).
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from typing import Optional

from .schema import JudgmentRequest, Verdict

# Truncation length for the input summary (log a summary, not the full text).
SNIPPET_MAX = 60


def input_hash(text: str) -> str:
    """SHA-256 of the input sentence. Used to correlate audit entries -- not a full-text
    store, and we don't promise you can reverse it back to the original."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def input_snippet(text: str, max_len: int = SNIPPET_MAX) -> str:
    """Input summary: truncated and newline-stripped, so the log doesn't become an
    aggregation point for sensitive raw text."""
    t = (text or "").replace("\n", " ").replace("\r", " ").strip()
    return t[:max_len] + ("…" if len(t) > max_len else "")


@dataclass
class AuditRecord:
    """One audit record (= replayable evidence for a single verdict)."""
    ts: float
    operation_id: Optional[str]
    input_hash: str
    input_snippet: str
    disposition: str
    category: str
    stage_fired: str
    reasons: list
    matched_rules: list
    online: bool
    scene: str
    # source-status summary (a summary, not the full source payload)
    source_ids: list
    gate_version: str
    rule_pack: str

    def to_dict(self) -> dict:
        return {
            "ts": round(self.ts, 3),
            "operation_id": self.operation_id,
            "input_hash": self.input_hash,
            "input_snippet": self.input_snippet,
            "disposition": self.disposition,
            "category": self.category,
            "stage_fired": self.stage_fired,
            "reasons": self.reasons,
            "matched_rules": self.matched_rules,
            "online": self.online,
            "scene": self.scene,
            "source_ids": self.source_ids,
            "gate_version": self.gate_version,
            "rule_pack": self.rule_pack,
        }


def build_record(req: JudgmentRequest, verdict: Verdict,
                 operation_id: Optional[str] = None,
                 ts: Optional[float] = None) -> AuditRecord:
    """Build an audit record from a request + verdict. This adds input_hash in the
    audit layer without modifying Verdict or the pipeline."""
    return AuditRecord(
        ts=ts if ts is not None else time.time(),
        operation_id=operation_id,
        input_hash=input_hash(req.utterance),
        input_snippet=input_snippet(req.utterance),
        disposition=verdict.disposition,
        category=verdict.category,
        stage_fired=verdict.stage_fired,
        reasons=list(verdict.reasons),
        matched_rules=list(verdict.matched_rules),
        online=verdict.provenance.get("online", req.online),
        scene=req.scene,
        source_ids=sorted(req.available_sources.keys()),
        gate_version=verdict.provenance.get("gate_version", ""),
        rule_pack=verdict.provenance.get("rule_pack", ""),
    )


class AuditLog:
    """JSONL audit-log writer. Append-only, one record per line, flushed
    immediately so it's readable right away."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._n = 0

    def write(self, record: AuditRecord) -> dict:
        """Append one audit record and return the persisted dict (handy for test
        assertions)."""
        d = record.to_dict()
        d["seq"] = self._n
        self._n += 1
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
        return d

    def write_request(self, req: JudgmentRequest, verdict: Verdict,
                      operation_id: Optional[str] = None) -> dict:
        return self.write(build_record(req, verdict, operation_id=operation_id))

    def read_all(self) -> list:
        """Read every record back (for tests / review). Returns [] if the file
        doesn't exist."""
        if not os.path.exists(self.path):
            return []
        out = []
        with open(self.path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out