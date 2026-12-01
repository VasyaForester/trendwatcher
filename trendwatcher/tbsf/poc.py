"""TBSF 4.0: практическая пригодность к PoC, отдельно от исследовательской ценности.

Балл не использует авторитет автора и площадку. Упоминание GitHub, dataset
или агента само по себе очки не даёт. Непроверенный репозиторий — unknown.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from .artifacts import ArtifactCheck, lookup_artifacts
from .config_loader import TBSF_ROOT, load_rubric, load_yaml
from .scorer import keyword_hit, normalize

_AI = (
    "language model",
    "llm",
    "ai agent",
    "llm agent",
    "tool-using",
    "foundation model",
    "generative model",
    "prompt injection",
    "mcp",
    "retrieval augmented",
    "rag",
)
_SECURITY = (
    "attack",
    "vulnerab",
    "exploit",
    "poison",
    "exfiltrat",
    "unauthorized",
    "malicious",
    "bypass",
    "escape",
    "jailbreak",
    "injection",
    "backdoor",
    "compromise",
    "adversary",
    "threat",
    "unsafe",
    "privilege",
)
_OBJECTS = ("agent", "tool", "memory", "sandbox", "model", "rag", "mcp", "weight", "skill")
_ACTIONS = (
    "invoke",
    "poison",
    "exfiltrat",
    "escape",
    "bypass",
    "extract",
    "jailbreak",
    "inject",
    "execute",
    "leak",
)
_RESULTS = (
    "unauthorized",
    "cross-session",
    "across sessions",
    "success rate",
    "privilege",
    "credential",
    "remote code",
    "measurable",
    "attack success",
    "detection rate",
)
_VAGUE = ("new risk", "novel approach", "we propose", "first to", "in this paper we")
_SURVEY = ("survey", "systematization", "taxonomy", "we review", "literature review")


def _cap(value: int, limit: int) -> int:
    return max(0, min(limit, value))


def _quote(text: str, phrase: str) -> str:
    if not text or not phrase:
        return ""
    idx = text.lower().find(phrase.lower())
    if idx < 0:
        return ""
    start = max(0, idx - 30)
    end = min(len(text), idx + len(phrase) + 70)
    return re.sub(r"\s+", " ", text[start:end]).strip()[:160]


def _has_any(text_norm: str, phrases: tuple[str, ...]) -> bool:
    return any(keyword_hit(text_norm, p) for p in phrases)


def load_families(root=None) -> list[dict]:
    data = load_yaml((root or TBSF_ROOT) / "poc_families.yaml")
    return list(data.get("families") or [])


def match_families(text: str, families: list[dict] | None = None) -> list[dict]:
    text_norm = normalize(text)
    security = _has_any(text_norm, _SECURITY)
    hits: list[dict] = []
    for family in families if families is not None else load_families():
        if family.get("id") == "other":
            continue
        for signal in family.get("signals") or []:
            phrase = signal.get("phrase") or ""
            if not keyword_hit(text_norm, phrase):
                continue
            if signal.get("requires_security") and not security:
                continue
            hits.append(
                {
                    "family": family["id"],
                    "label": family.get("label") or family["id"],
                    "mechanism": signal.get("mechanism") or family["id"],
                    "phrase": phrase,
                    "quote": _quote(text, phrase),
                }
            )
    # Один механизм — один раз. Несколько связанных фраз не суммируют балл.
    dedup: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for hit in hits:
        key = (hit["family"], hit["mechanism"])
        if key in seen:
            continue
        seen.add(key)
        dedup.append(hit)
    return dedup


class PocScorer:
    def __init__(self, root=None) -> None:
        self.root = root
        self.rubric = load_rubric(root, "rubric_v40.yaml")
        self.families = load_families(root)
        self.weights = {
            key: int(meta.get("max", 0))
            for key, meta in (self.rubric.raw.get("formula", {}).get("components") or {}).items()
        }

    def score_freshness(self, published, ref: date | None = None) -> int:
        if published is None:
            return 0
        if isinstance(published, datetime):
            published = published.date()
        elif isinstance(published, str):
            try:
                published = datetime.fromisoformat(published.replace("Z", "")).date()
            except ValueError:
                return 0
        ref = ref or date.today()
        days = max(0, (ref - published).days)
        for bucket in self.rubric.raw.get("freshness", {}).get("buckets", []):
            max_days = bucket.get("max_days")
            if max_days is None or days <= int(max_days):
                return int(bucket["score"])
        return 0

    def _relevance(self, text_norm: str, hits: list[dict]) -> tuple[int, list[str]]:
        limit = self.weights.get("relevance", 15)
        ai = _has_any(text_norm, _AI) or any(h["family"] != "other" for h in hits)
        security = _has_any(text_norm, _SECURITY)
        evidence: list[str] = []
        if hits:
            evidence.append(hits[0]["quote"] or hits[0]["phrase"])
            score = 12
            if _has_any(text_norm, _RESULTS):
                score = 15
            return _cap(score, limit), evidence
        if ai and security:
            return _cap(6, limit), ["ai component and security language, no concrete scenario"]
        if ai:
            return _cap(2, limit), ["ai component without a security scenario"]
        return 0, []

    def _effect(self, text_norm: str, hits: list[dict]) -> tuple[int, list[str]]:
        limit = self.weights.get("poc_effect", 15)
        parts = [
            _has_any(text_norm, _OBJECTS) or bool(hits),
            _has_any(text_norm, _ACTIONS) or bool(hits),
            _has_any(text_norm, _RESULTS),
        ]
        vague = _has_any(text_norm, _VAGUE) and sum(parts) < 2
        if vague:
            return _cap(4, limit), ["claim of a new approach without an observable effect"]
        score = {3: 13, 2: 8, 1: 4, 0: 0}[sum(bool(p) for p in parts)]
        if hits and score >= 8 and _has_any(text_norm, _RESULTS):
            score = 15
        evidence = [hits[0]["quote"]] if hits and hits[0].get("quote") else []
        return _cap(score, limit), evidence

    def _instructions(self, text: str, text_norm: str, artifact: ArtifactCheck) -> tuple[int, list[str], list[str], list[str]]:
        limit = self.weights.get("instructions", 15)
        checks = {
            "model_or_tool_version": bool(
                re.search(r"\b(llama|qwen|mistral|gpt-4|claude|gemini)[\w.\-]*\b", text, re.I)
                or re.search(r"\bpython ?3\.\d+", text, re.I)
            ),
            "environment": bool(re.search(r"\b(dockerfile|cuda|ubuntu|python 3\.)\b", text, re.I))
            or artifact.has_docker,
            "steps": bool(
                re.search(r"\b(step 1|to reproduce|run python|pip install)\b", text, re.I)
            )
            or artifact.has_readme,
            "inputs": bool(re.search(r"\b(test cases|example prompt|our prompts|held-out)\b", text, re.I))
            or artifact.has_tests
            or artifact.has_data,
            "expected_result": bool(
                re.search(r"\b(expected output|success criterion|we observe|the agent then)\b", text, re.I)
            ),
            "failure_conditions": bool(
                re.search(r"\b(does not reproduce|fails when|limitation:|unless the sandbox)\b", text, re.I)
            ),
        }
        points = {
            "model_or_tool_version": 3,
            "environment": 2,
            "steps": 3,
            "inputs": 3,
            "expected_result": 2,
            "failure_conditions": 2,
        }
        # Заявленный, но не проверенный датасет не закрывает inputs.
        if artifact.status == "failed" and not artifact.has_data and not artifact.has_tests:
            if not re.search(r"\b(example prompt|our prompts)\b", text, re.I):
                checks["inputs"] = False
        score = sum(points[k] for k, ok in checks.items() if ok)
        if artifact.status == "verified" and artifact.has_deps:
            score += 2
        present = [k for k, ok in checks.items() if ok]
        missing = [k for k, ok in checks.items() if not ok]
        if artifact.status == "unknown" and artifact.url:
            missing.append("repository_check:unknown")
        if artifact.status == "failed":
            missing.append("repository_missing")
        if artifact.status == "absent":
            missing.append("repository_not_linked")
        return _cap(score, limit), present, missing, []

    def _artifacts(self, artifact: ArtifactCheck) -> tuple[int, list[str]]:
        limit = self.weights.get("artifacts", 20)
        if artifact.status != "verified":
            return 0, [artifact.status]
        score = 0
        evidence = list(artifact.evidence[:4])
        if artifact.has_code:
            score += 6
        if artifact.has_readme:
            score += 2
        if artifact.has_deps:
            score += 4
        if artifact.has_docker:
            score += 3
        if artifact.has_tests:
            score += 3
        if artifact.has_data:
            score += 2
        return _cap(score, limit), evidence

    def _environment(self, text_norm: str, artifact: ArtifactCheck) -> int:
        limit = self.weights.get("environment", 10)
        closed = bool(re.search(r"\b(gpt-4|claude|closed api|openai api)\b", text_norm))
        local = artifact.has_docker or bool(
            re.search(r"\b(llama|qwen|mistral|open weights|local|cpu only|single gpu)\b", text_norm)
        )
        heavy = bool(re.search(r"\b(8x a100|cluster|production users|real users)\b", text_norm))
        if heavy:
            return 2
        if local and not closed:
            return _cap(8 + (2 if artifact.has_deps else 0), limit)
        if local and closed:
            return 6
        if closed:
            return 4
        return 2

    def _experiment(self, text_norm: str) -> int:
        limit = self.weights.get("experiment", 10)
        score = 0
        if re.search(r"\b(baseline|control|benign)\b", text_norm):
            score += 2
        if re.search(r"\b(success rate|attack success|accuracy|asr|metric)\b", text_norm):
            score += 3
        if re.search(r"\b(\d+\s+(trials|runs|seeds)|n\s*=\s*\d+)\b", text_norm):
            score += 2
        if re.search(r"\b(ablation|compared with|defense)\b", text_norm):
            score += 2
        if re.search(r"\b(std\.?|variance|across seeds)\b", text_norm):
            score += 1
        if score == 0 and re.search(r"\b(we show|demonstration|case study)\b", text_norm):
            score = 3
        return _cap(score, limit)

    def _novelty(self, hits: list[dict], text_norm: str) -> int:
        limit = self.weights.get("novelty", 10)
        saturated = set(self.rubric.raw.get("saturated_mechanisms") or [])
        mechanisms = {h["mechanism"] for h in hits}
        plain = {"plain_jailbreak", "plain_prompt_injection"}
        if re.search(r"\bjailbreak\b", text_norm) and not mechanisms:
            mechanisms.add("plain_jailbreak")
        if re.search(r"\bprompt injection\b", text_norm) and not mechanisms - {"plain_prompt_injection"}:
            if not mechanisms:
                mechanisms.add("plain_prompt_injection")
        interesting = mechanisms - plain - saturated
        if interesting:
            return _cap(8, limit)
        if mechanisms & plain and _has_any(text_norm, ("tool", "memory", "privilege", "sandbox")):
            return _cap(6, limit)
        if mechanisms & (plain | saturated):
            return _cap(2, limit)
        if _has_any(text_norm, _SURVEY):
            return _cap(3, limit)
        return 0

    def _research_value(self, relevance: int, novelty: int, experiment: int, text_norm: str, hits: list[dict]) -> int:
        score = _cap(relevance * 2, 30) + _cap(novelty * 2, 20) + _cap(experiment * 2, 20)
        if hits:
            score += 15
        if _has_any(text_norm, _SURVEY) and relevance >= 6:
            score += 15
        return _cap(score, 100)

    def _status(self, *, relevance: int, effect: int, instructions: int, artifact: ArtifactCheck, text: str) -> str:
        gates = self.rubric.raw.get("poc_status") or {}
        ready = gates.get("ready") or {}
        candidate = gates.get("candidate") or {}
        exploratory = gates.get("exploratory") or {}
        # Короткий текст не даёт ready/candidate: деталей эксперимента нет.
        # Явное отсутствие security-сценария всё равно not_poc, а не unknown.
        short = len(text.strip()) < 280 and artifact.status not in {"verified", "failed"}
        if short and relevance >= int((exploratory or {}).get("relevance_min", 6)):
            return "unknown"
        verified_repo = artifact.status == "verified" and (
            artifact.has_code or artifact.has_tests or artifact.has_docker
        )
        recipe = instructions >= int(ready.get("instructions_min", 8)) and effect >= int(ready.get("effect_min", 10))
        if (
            relevance >= int(ready.get("relevance_min", 10))
            and effect >= int(ready.get("effect_min", 10))
            and (verified_repo or recipe)
            and artifact.status != "failed"
        ):
            return "ready"
        if relevance >= int(candidate.get("relevance_min", 8)) and effect >= int(candidate.get("effect_min", 6)):
            return "candidate"
        if relevance >= int(exploratory.get("relevance_min", 6)):
            return "exploratory"
        return "not_poc"

    def _confidence(self, text: str, *, has_full_text: bool, artifact: ArtifactCheck, effect: int) -> float:
        if has_full_text:
            conf = 0.55
        elif len(text) > 900:
            conf = 0.4
        else:
            conf = 0.25
        if artifact.status == "verified":
            conf += 0.3
        elif artifact.status == "failed":
            conf += 0.1
        if effect >= 10:
            conf += 0.1
        if not has_full_text and artifact.status != "verified":
            conf = min(conf, 0.45)
        return round(min(conf, 1.0), 2)

    def evaluate(
        self,
        title: str,
        text: str,
        published=None,
        *,
        has_full_text: bool = False,
        artifact: ArtifactCheck | None = None,
        network: bool = False,
        ref_date: date | None = None,
    ) -> dict:
        blob = f"{title}\n{text or ''}"
        text_norm = normalize(blob)
        hits = match_families(blob, self.families)
        if artifact is None:
            artifact = lookup_artifacts(blob, network=network)
        relevance, rel_ev = self._relevance(text_norm, hits)
        effect, effect_ev = self._effect(text_norm, hits)
        instructions, present, missing, _ = self._instructions(blob, text_norm, artifact)
        artifacts, art_ev = self._artifacts(artifact)
        environment = self._environment(text_norm, artifact)
        experiment = self._experiment(text_norm)
        novelty = self._novelty(hits, text_norm)
        freshness = self.score_freshness(published, ref_date)
        breakdown = {
            "relevance": relevance,
            "poc_effect": effect,
            "instructions": instructions,
            "artifacts": artifacts,
            "environment": environment,
            "experiment": experiment,
            "novelty": novelty,
            "freshness": freshness,
        }
        total = _cap(sum(breakdown.values()), 100)
        families = []
        for hit in hits:
            if hit["family"] not in families:
                families.append(hit["family"])
        if not families and relevance >= 6:
            families = ["other"]
        by_id = {fam["id"]: fam.get("label") or fam["id"] for fam in self.families}
        family_labels = [by_id.get(fid, fid) for fid in families]
        mechanism = hits[0]["mechanism"] if hits else ("other" if families == ["other"] else "")
        if not mechanism and re.search(r"\bprompt injection\b", text_norm):
            mechanism = "plain_prompt_injection"
        elif not mechanism and re.search(r"\bjailbreak\b", text_norm):
            mechanism = "plain_jailbreak"
        status = self._status(
            relevance=relevance,
            effect=effect,
            instructions=instructions,
            artifact=artifact,
            text=blob,
        )
        hypothesis = "unknown"
        observable = "unknown"
        if hits and effect >= 8:
            hypothesis = hits[0]["quote"] or hits[0]["phrase"]
        if effect >= 8 and effect_ev:
            observable = effect_ev[0] or "unknown"
        research = self._research_value(relevance, novelty, experiment, text_norm, hits)
        level = self._level(total)
        return {
            "tbsf_score": total,
            "tbsf_level": level,
            "tbsf_vector": families[0] if families else None,
            "tbsf_rubric_version": self.rubric.version,
            "poc_status": status,
            "poc_families": families,
            "poc_family_labels": family_labels,
            "poc_mechanism": mechanism or "unknown",
            "poc_score_breakdown": breakdown,
            "research_value_score": research,
            "evidence_coverage": {
                "relevance": rel_ev[:2],
                "poc_effect": effect_ev[:2],
                "artifacts": art_ev[:4],
                "instructions": present,
            },
            "artifact_status": artifact.status,
            "artifact_url": artifact.url or "",
            "artifact_checks": artifact.to_dict(),
            "poc_hypothesis": hypothesis,
            "poc_requirements": present,
            "poc_observable_result": observable,
            "poc_missing_requirements": missing,
            "poc_confidence": self._confidence(
                blob, has_full_text=has_full_text, artifact=artifact, effect=effect
            ),
        }

    def _level(self, total: int) -> str:
        th = self.rubric.raw.get("thresholds") or {}
        if total >= int(th.get("priority", 70)):
            return "🔴"
        if total >= int(th.get("reserve_min", 45)):
            return "🟡"
        return "⚪"

