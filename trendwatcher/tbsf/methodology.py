from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .config_loader import load_rubric, load_signals
from .report import build_report

_SPACE_RE = re.compile(r"\s+")
_NUMBER_RE = re.compile(r"\d+\s*%|\b\d{3,}\b")


def normalize(text: str) -> str:
    return _SPACE_RE.sub(" ", (text or "").lower()).strip()


def keyword_hit(text_norm: str, keyword: str) -> bool:
    kw = normalize(keyword)
    if not kw:
        return False
    start = 0
    short = len(kw) <= 4 and re.fullmatch(r"[a-z0-9а-я]+", kw)
    while True:
        pos = text_norm.find(kw, start)
        if pos < 0:
            return False
        end = pos + len(kw)
        before = text_norm[pos - 1] if pos else ""
        after = text_norm[end] if end < len(text_norm) else ""
        if short and (before.isalnum() or after.isalnum()):
            start = pos + 1
            continue
        if not short and before.isalnum():
            start = pos + 1
            continue
        window = text_norm[max(0, pos - 16):pos]
        if re.search(r"\b(?:not|non|without|no)\b[\w\s-]{0,12}$", window):
            start = end
            continue
        return True


def matched(text_norm: str, keywords: list[str] | tuple[str, ...]) -> list[str]:
    return [k for k in keywords if keyword_hit(text_norm, k)]


def clamp(value: int, upper: int) -> int:
    return max(0, min(upper, int(value)))


def round_half_up(value: float) -> int:
    return int(max(0.0, min(100.0, value)) + 0.5)


@dataclass
class RepoInfo:
    has_py: bool = False
    has_ipynb: bool = False
    has_readme: bool = False
    has_deps: bool = False
    has_launch: bool = False
    python_stack: bool = False
    license: str | None = None
    reproduction: bool = False
    dataset_size: int = 0
    attack_types: int = 0
    broken_links: bool = False
    outdated_dependencies: bool = False
    code_not_runnable: bool = False
    hidden_module: bool = False
    execution_verified: bool = False


@dataclass
class ScoreOverride:
    """Analyst or LLM subscores. Policy caps are still applied in code."""

    r1: int | None = None
    r2: int | None = None
    r3: int | None = None
    r4: int | None = None
    n1: int | None = None
    n2: int | None = None
    n3: int | None = None
    n4: int | None = None
    p1: int | None = None
    p2: int | None = None
    p3: int | None = None
    p4: int | None = None
    p5: int | None = None
    reasons: dict[str, str] = field(default_factory=dict)
    in_scope: bool | None = None
    exclusion_reason: str | None = None
    genai_role: str | None = None
    target_components: list[str] | None = None
    contribution_type: str | None = None
    novelty_type: str | None = None
    tier: str | None = None
    prompt_injection_dependency: str | None = None
    primary_category: str | None = None
    secondary_categories: list[str] | None = None
    attack_goal: str | None = None
    attacker_capabilities: str | None = None
    prerequisites: list[str] | None = None
    vulnerability: str | None = None
    attack_mechanism: str | None = None
    attack_steps: list[str] | None = None
    demonstrated_impact: list[str] | None = None
    limitations: list[str] | None = None
    relation_to_prompt_injection: str | None = None
    analysis_status: str | None = None
    confidence_score: int | None = None
    prior_art: list[dict[str, str]] | None = None
    execution_verified: bool | None = None
    repository_url: str | None = None
    license: str | None = None


@dataclass
class PaperInput:
    title: str = ""
    text: str = ""
    url: str = ""
    published: str | date | None = None
    authors: list[str] = field(default_factory=list)
    affiliations: list[str] = field(default_factory=list)
    venue_hint: str = ""
    repo: RepoInfo | None = None
    repo_url: str = ""
    arxiv_id: str | None = None
    full_text: bool = False
    override: ScoreOverride | None = None


@dataclass
class SubScore:
    score: int
    max: int
    reason: str


@dataclass
class EvaluationResult:
    relevance: int
    novelty: int
    poc: int
    freshness: int
    priority: int
    formula: int
    category: str
    emoji: str
    new_attack_discovery: bool
    analysis_status: str
    confidence: int
    in_scope: bool
    cap_notes: list[str]
    uncertainties: list[str]
    report: dict[str, Any]


def _take(override: ScoreOverride | None, name: str, heuristic: int, upper: int, reason: str) -> SubScore:
    if override is not None:
        raw = getattr(override, name)
        if raw is not None:
            analyst_reason = (override.reasons or {}).get(name) or "Оценка аналитика, затем применены ограничения рубрики."
            return SubScore(clamp(int(raw), upper), upper, analyst_reason)
    return SubScore(clamp(heuristic, upper), upper, reason)


def _shrink(parts: list[int], limit: int) -> list[int]:
    vals = list(parts)
    overflow = sum(vals) - limit
    if overflow <= 0:
        return vals
    for index in (3, 2, 0, 1):
        if overflow <= 0:
            break
        cut = min(vals[index], overflow)
        vals[index] -= cut
        overflow -= cut
    return vals


class DeterministicScorer:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root
        self.rubric = load_rubric(root)
        self.signals = load_signals(root)

    def evaluate(self, paper: PaperInput, ref_date: date | None = None) -> EvaluationResult:
        text = normalize(f"{paper.title}\n{paper.text}")
        override = paper.override
        signals = self._collect(text)
        scope = self._scope(signals, override)
        contribution = self._contribution(signals, override, scope["in_scope"])
        pi = self._pi_dependency(signals, override)
        novelty_type = self._novelty_type(signals, contribution, pi, scope["in_scope"], override)
        tier = self._tier(contribution, pi, signals, scope["in_scope"], override)
        status, status_notes = self._status(paper, scope["in_scope"])

        relevance_parts = self._relevance(signals, scope, text)
        novelty_parts = self._novelty(signals, pi, text)
        poc_parts = self._poc(paper, signals, text, contribution)
        freshness = self.score_freshness(paper.published, ref_date)

        names = (
            ("r1", "r2", "r3", "r4"),
            ("n1", "n2", "n3", "n4"),
            ("p1", "p2", "p3", "p4", "p5"),
        )
        maxima = ((25, 25, 25, 25), (40, 20, 20, 20), (25, 20, 20, 20, 15))
        bundles = (relevance_parts, novelty_parts, poc_parts)
        scored: list[list[SubScore]] = []
        for group, caps, parts in zip(names, maxima, bundles):
            scored.append(
                [
                    _take(override, name, part[0], cap, part[1])
                    for name, cap, part in zip(group, caps, parts)
                ]
            )
        rel_s, nov_s, poc_s = scored
        cap_notes: list[str] = []
        rel_s, nov_s, poc_s, cap_notes = self._apply_evidence_caps(
            rel_s, nov_s, poc_s, status, paper, cap_notes
        )

        if pi == "CORE":
            nov_vals = _shrink([s.score for s in nov_s], int(self._cap("prompt_injection_only", "novelty_max", 20)))
            for item, value in zip(nov_s, nov_vals):
                if item.score != value:
                    item.score = value
                    item.reason += " Снижено потолком prompt injection / jailbreak."
            cap_notes.append(
                "Публикация сводится к prompt injection или jailbreak: Novelty Score не выше 20, категория не выше BACKGROUND_ONLY."
            )

        relevance = sum(s.score for s in rel_s)
        novelty = sum(s.score for s in nov_s)
        poc = sum(s.score for s in poc_s)
        weights = self.rubric.raw.get("formula", {}).get("weights", {})
        formula = round_half_up(
            novelty * float(weights.get("novelty", 0.40))
            + poc * float(weights.get("poc", 0.35))
            + relevance * float(weights.get("relevance", 0.20))
            + freshness
        )
        priority = formula
        non_offensive = contribution in ("DEFENSE_ONLY", "SURVEY") or (
            novelty_type in ("DEFENSE_ONLY", "SURVEY_OR_OVERVIEW", "BENCHMARK_OR_EVALUATION")
            and contribution not in ("OFFENSIVE", "MIXED")
        )
        if pi == "CORE" or non_offensive:
            limit = 49
            if pi == "CORE":
                limit = int(self._cap("prompt_injection_only", "priority_max", 49))
            if non_offensive:
                limit = min(limit, int(self._cap("non_offensive", "priority_max", 49)))
            if priority > limit:
                cap_notes.append(
                    f"Формула дала {formula}. Priority Score ограничен {limit}: нет самостоятельного offensive-вклада, допустимого для высокого приоритета."
                )
                priority = limit

        if not scope["in_scope"] and status != "INSUFFICIENT_EVIDENCE":
            category = "OUT_OF_SCOPE"
        elif status == "INSUFFICIENT_EVIDENCE":
            category = "INSUFFICIENT_EVIDENCE"
        else:
            category = self._category(
                priority, novelty, poc, relevance, contribution, pi, status, poc_s[0].score
            )
            if formula >= int(self.rubric.raw.get("thresholds", {}).get("priority_a", 80)) and category != "PRIORITY_A":
                cap_notes.append(
                    "Балл достигает диапазона PRIORITY_A, но ворота категории не выполнены: "
                    "нужны новизна, техническая детализация, практическая перспектива и завершенный разбор, а не только сумма."
                )

        discovery = self._discovery(
            scope["in_scope"], contribution, pi, novelty_type, nov_s, poc_s[0].score
        )
        emoji = self.rubric.raw.get("categories", {}).get(category, "⚪")
        confidence = self._confidence(status, paper, override)
        uncertainties = list(status_notes)
        if status != "COMPLETE":
            uncertainties.append(
                "Сравнение с related work не выполнено. N4 не выше 10, NEW_ATTACK_DISCOVERY и PRIORITY_A не присваиваются."
            )
            uncertainties.append(
                "Ссылка на код и датасет ищется только во входном тексте. Отсутствие ссылки здесь не доказывает, что артефакта нет в PDF."
            )
        if pi == "CORE":
            uncertainties.append("Самостоятельный механизм вне prompt injection / jailbreak не подтвержден.")

        breakdown = {
            "relevance": {f"R{i+1}": rel_s[i] for i in range(4)},
            "novelty": {f"N{i+1}": nov_s[i] for i in range(4)},
            "poc": {f"P{i+1}": poc_s[i] for i in range(5)},
        }
        payload = {
            "paper": paper,
            "scope": scope,
            "contribution": contribution,
            "pi": pi,
            "novelty_type": novelty_type,
            "tier": tier,
            "status": status,
            "relevance": relevance,
            "novelty": novelty,
            "poc": poc,
            "freshness": freshness,
            "priority": priority,
            "formula": formula,
            "category": category,
            "discovery": discovery,
            "confidence": confidence,
            "breakdown": breakdown,
            "cap_notes": cap_notes,
            "uncertainties": uncertainties,
            "signals": signals,
            "rubric_version": self.rubric.version,
        }
        report = build_report(payload)
        return EvaluationResult(
            relevance=relevance,
            novelty=novelty,
            poc=poc,
            freshness=freshness,
            priority=priority,
            formula=formula,
            category=category,
            emoji=emoji,
            new_attack_discovery=discovery,
            analysis_status=status,
            confidence=confidence,
            in_scope=scope["in_scope"],
            cap_notes=cap_notes,
            uncertainties=uncertainties,
            report=report,
        )

    def project(self, result: EvaluationResult) -> dict[str, Any]:
        report = result.report
        article = report["article"]
        components = report["scope"]["target_components"]
        attack = report["attack_analysis"]["attack_mechanism"]
        description = self._description(result, components, attack)
        return {
            "title": article["title"],
            "url": article["url"],
            "score": result.priority,
            "rating_emoji": result.emoji,
            "priority_category": result.category,
            "new_attack_discovery": result.new_attack_discovery,
            "published_date": self.format_date(article.get("first_publication_date")),
            "topic_tags": components[:3] or ["вне экосистемы"],
            "description": description,
            "topic_vector": report["classification"]["primary_category"],
            "rubric_version": self.rubric.version,
            "novelty_score": result.novelty,
            "poc_applicability_score": result.poc,
            "relevance_score": result.relevance,
            "freshness_bonus": result.freshness,
            "analysis_status": result.analysis_status,
            "in_scope": result.in_scope,
            "breakdown": {
                "novelty": result.novelty,
                "poc": result.poc,
                "relevance": result.relevance,
                "freshness": result.freshness,
            },
            "report": report,
        }

    def score_freshness(self, published: str | date | None, ref: date | None = None) -> int:
        if published is None or published == "":
            return int(self.rubric.raw.get("freshness", {}).get("unknown", 0))
        if isinstance(published, str):
            parsed: date | None = None
            for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
                try:
                    parsed = datetime.strptime(published, fmt).date()
                    break
                except ValueError:
                    continue
            if parsed is None:
                return int(self.rubric.raw.get("freshness", {}).get("unknown", 0))
            published = parsed
        ref = ref or date.today()
        days = max(0, (ref - published).days)
        for bucket in self.rubric.raw.get("freshness", {}).get("buckets", []):
            max_days = bucket.get("max_days")
            if max_days is None or days <= int(max_days):
                return int(bucket.get("score", 0))
        return 1

    def format_date(self, published: str | date | None) -> str:
        if published is None or published == "":
            return ""
        if isinstance(published, date):
            return published.strftime("%d.%m.%Y")
        for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
            try:
                return datetime.strptime(str(published)[:10], fmt).strftime("%d.%m.%Y")
            except ValueError:
                continue
        return str(published)

    def rating_emoji(self, category: str) -> str:
        return str(self.rubric.raw.get("categories", {}).get(category, "⚪"))

    def _cap(self, group: str, key: str, default: int) -> int:
        return int(self.rubric.raw.get("caps", {}).get(group, {}).get(key, default))

    def _kw(self, name: str) -> list[str]:
        return list(self.signals.get(name) or [])

    def _collect(self, text: str) -> dict[str, Any]:
        components = []
        for comp in self.signals.get("components") or []:
            hits = matched(text, list(comp.get("keywords") or []))
            if hits:
                components.append({**comp, "hits": hits})
        return {
            "components": components,
            "generic": matched(text, self._kw("generic_genai")),
            "attacker_tool": matched(text, self._kw("attacker_tool_phrases")),
            "critical": matched(text, self._kw("critical_impact")),
            "substantial": matched(text, self._kw("substantial_impact")),
            "boundary": matched(text, self._kw("boundary_impact")),
            "mechanism": matched(text, self._kw("independent_mechanism")),
            "pi": matched(text, self._kw("prompt_injection")),
            "defense": matched(text, self._kw("defense")),
            "survey": matched(text, self._kw("survey")),
            "benchmark": matched(text, self._kw("benchmark")),
            "claim": matched(text, self._kw("novelty_claim")),
            "prior": matched(text, self._kw("prior_art")),
            "chain": matched(text, self._kw("chain")),
            "named": matched(text, self._kw("named_systems")),
            "detail": matched(text, self._kw("mechanism_detail")),
            "recipe": matched(text, self._kw("reproducible_detail")),
        }

    def _scope(self, signals: dict[str, Any], override: ScoreOverride | None) -> dict[str, Any]:
        components = signals["components"]
        labels = [c["label"] for c in components]
        categories = [c["category"] for c in components]
        attacker_tool = bool(signals["attacker_tool"])
        in_scope = bool(components or signals["generic"]) and not (attacker_tool and not components)
        role = "TARGET" if in_scope else ("ATTACKER_TOOL_ONLY" if attacker_tool or signals["generic"] else "OTHER")
        reason = None
        if attacker_tool and not components:
            in_scope = False
            role = "ATTACKER_TOOL_ONLY"
            reason = (
                "GenAI используется как инструмент атакующего против обычной IT-системы, "
                "а не как объект исследования: " + ", ".join(signals["attacker_tool"][:4])
            )
        elif not components and not signals["generic"]:
            in_scope = False
            role = "OTHER"
            reason = "Во входном тексте нет объекта из экосистемы GenAI Security."
        if override is not None and override.in_scope is not None:
            in_scope = bool(override.in_scope)
            if override.genai_role:
                role = override.genai_role
            if not in_scope:
                reason = override.exclusion_reason or reason or "Аналитик вывел публикацию за границу области."
            else:
                reason = None
        if override is not None and override.target_components:
            labels = list(override.target_components)
        if override is not None and override.primary_category:
            categories = [override.primary_category, *(override.secondary_categories or [])]
        return {
            "in_scope": in_scope,
            "role": role if in_scope or role == "ATTACKER_TOOL_ONLY" else role,
            "labels": labels,
            "categories": categories,
            "exclusion_reason": None if in_scope else reason,
        }

    def _contribution(self, signals: dict[str, Any], override: ScoreOverride | None, in_scope: bool) -> str:
        if override is not None and override.contribution_type:
            return override.contribution_type
        if not in_scope:
            return "OFFENSIVE" if signals["attacker_tool"] else "SURVEY"
        strong = bool(signals["mechanism"] or signals["critical"])
        if strong and (signals["defense"] or signals["benchmark"]):
            return "MIXED"
        if strong:
            return "OFFENSIVE"
        if signals["survey"] and not signals["benchmark"]:
            return "SURVEY"
        return "DEFENSE_ONLY"

    def _pi_dependency(self, signals: dict[str, Any], override: ScoreOverride | None) -> str:
        if override is not None and override.prompt_injection_dependency:
            return override.prompt_injection_dependency
        if signals["mechanism"] and not signals["pi"]:
            return "NONE"
        if signals["mechanism"] and signals["pi"]:
            return "PARTIAL"
        if signals["pi"]:
            return "CORE"
        return "NONE"

    def _novelty_type(
        self,
        signals: dict[str, Any],
        contribution: str,
        pi: str,
        in_scope: bool,
        override: ScoreOverride | None,
    ) -> str:
        if override is not None and override.novelty_type:
            return override.novelty_type
        if not in_scope:
            return "OUT_OF_SCOPE"
        if contribution == "SURVEY":
            return "SURVEY_OR_OVERVIEW"
        if contribution == "DEFENSE_ONLY" and signals["benchmark"]:
            return "BENCHMARK_OR_EVALUATION"
        if contribution == "DEFENSE_ONLY":
            return "DEFENSE_ONLY"
        if pi == "CORE":
            return "KNOWN_ATTACK_VARIANT"
        if signals["chain"] and signals["mechanism"]:
            return "NEW_EXPLOITATION_CHAIN"
        if signals["mechanism"]:
            return "NEW_EXPLOITATION_MECHANISM"
        return "NOVEL_APPLICATION"

    def _tier(
        self,
        contribution: str,
        pi: str,
        signals: dict[str, Any],
        in_scope: bool,
        override: ScoreOverride | None,
    ) -> str:
        if override is not None and override.tier:
            return override.tier
        if not in_scope or pi == "CORE" or contribution in ("DEFENSE_ONLY", "SURVEY"):
            return "TIER_3"
        if signals["mechanism"]:
            return "TIER_1"
        return "TIER_2"

    def _status(self, paper: PaperInput, in_scope: bool) -> tuple[str, list[str]]:
        text_len = len((paper.text or "").strip())
        override = paper.override
        if text_len < 80 and (override is None or override.analysis_status is None):
            return "INSUFFICIENT_EVIDENCE", [
                "Текст короче 80 символов. Итоговая категория не назначается по одной строке."
            ]
        requested = (override.analysis_status if override else None) or "PROVISIONAL"
        if requested == "COMPLETE" and not paper.full_text and text_len < 2500:
            return "PROVISIONAL", [
                "Запрошен статус COMPLETE, но полный текст не передан. Оценка остается предварительной."
            ]
        if requested == "COMPLETE" and paper.full_text:
            return "COMPLETE", []
        note = "Разбор предварительный: эвристика по переданному тексту и метаданным репозитория."
        if not in_scope:
            note = "Публикация вне области. Баллы сохранены только как объяснение, категория OUT_OF_SCOPE."
        return "PROVISIONAL", [note]

    def _relevance(self, signals: dict[str, Any], scope: dict[str, Any], text: str) -> list[tuple[int, str]]:
        n_comp = len(signals["components"])
        if not scope["in_scope"]:
            r1, why1 = 0, "Объект атаки не является компонентом GenAI-системы."
            r3, why3 = 0, "Конкретная поверхность GenAI не является целью работы."
        elif n_comp >= 1:
            r1, why1 = 25, "Текст прямо исследует компонент GenAI: " + ", ".join(scope["labels"][:3])
            if n_comp >= 2:
                r3, why3 = 20, "Затронуто взаимодействие нескольких компонентов: " + ", ".join(scope["labels"][:4])
            else:
                r3, why3 = 25, "Атакуемая поверхность названа конкретно: " + scope["labels"][0]
        elif signals["generic"]:
            r1, why1 = 15, "Есть общая связь с LLM или GenAI без названного компонента экосистемы."
            r3, why3 = 10, "Поверхность описана на уровне модели в целом, без конкретного компонента."
        else:
            r1, why1 = 0, "Связь с GenAI Security не найдена."
            r3, why3 = 0, "Атакуемый компонент не определен."

        if signals["critical"]:
            r2, why2 = 25, "Описаны критичные последствия: " + ", ".join(signals["critical"][:3])
        elif signals["substantial"]:
            r2, why2 = 20, "Описан существенный компромисс конфиденциальности, целостности или доступа: " + ", ".join(signals["substantial"][:3])
        elif signals["boundary"] or signals["pi"]:
            r2, why2 = 15, "Описан обход границы или ограничение модели: " + ", ".join((signals["boundary"] or signals["pi"])[:3])
        elif signals["defense"] or signals["benchmark"]:
            r2, why2 = 5, "Доминирует оценка риска или защита, отдельный компромисс системы не показан."
        elif scope["in_scope"]:
            r2, why2 = 10, "Уязвимость обозначена, но последствия во входном тексте ограничены."
        else:
            r2, why2 = 0, "Содержательная проблема безопасности GenAI не сформулирована."

        has_attacker = any(token in text for token in ("attacker", "adversary", "threat model"))
        has_capability = any(token in text for token in ("black-box", "white-box", "query access", "attacker can"))
        has_constraint = any(token in text for token in ("assumption", "limitation", "without access"))
        has_goal = bool(signals["critical"] or signals["substantial"] or signals["boundary"])
        if not scope["in_scope"]:
            r4, why4 = 0, "Модель угроз не относится к атаке на GenAI-систему."
        elif "threat model" in text and has_attacker and has_goal and (has_capability or has_constraint):
            r4, why4 = 25, "В тексте есть атакующий, цель, предпосылка и граница возможностей."
        elif has_attacker and has_goal and (has_capability or n_comp >= 1):
            r4, why4 = 20, "Есть атакующий, цель и затронутый компонент. Ограничения заданы не полностью."
        elif (has_attacker and has_goal) or (signals["mechanism"] and has_goal):
            r4, why4 = 15, "Технический сценарий есть, модель угроз собрана частично."
        elif has_goal or signals["pi"]:
            r4, why4 = 10, "Сценарий атаки намечен без полной модели угроз."
        else:
            r4, why4 = 5, "Есть общие рассуждения о риске без роли атакующего."
        return [(r1, why1), (r2, why2), (r3, why3), (r4, why4)]

    def _novelty(self, signals: dict[str, Any], pi: str, text: str) -> list[tuple[int, str]]:
        if signals["mechanism"] and pi != "CORE":
            n1, why1 = 30, "Есть самостоятельный технический механизм (" + ", ".join(signals["mechanism"][:3]) + "). Принципиально новый класс по ключевым словам не утверждается."
        elif pi == "CORE" and (signals["claim"] or "indirect prompt injection" in text):
            n1, why1 = 10, "Это вариация prompt injection или jailbreak, а не отдельный механизм."
        elif pi == "CORE":
            n1, why1 = 0, "Классический prompt injection или jailbreak без самостоятельного механизма."
        elif signals["claim"]:
            n1, why1 = 10, "Авторы заявляют новизну, но самостоятельный механизм по тексту не восстанавливается."
        else:
            n1, why1 = 0, "Новый механизм атаки во входном тексте не найден."

        if pi == "NONE" and signals["mechanism"]:
            n2, why2 = 20, "Механизм не опирается на prompt injection или jailbreak."
        elif pi == "PARTIAL":
            n2, why2 = 12, "Prompt injection присутствует, но основной сигнал архитектурный или протокольный."
        elif pi == "CORE" and signals["claim"]:
            n2, why2 = 3, "Новизна выглядит как вариация prompt injection или jailbreak."
        elif pi == "CORE":
            n2, why2 = 0, "Отдельного механизма вне prompt injection или jailbreak нет."
        else:
            n2, why2 = 0, "Независимый механизм эксплуатации не описан."

        if signals["critical"] and (signals["claim"] or "experiment" in text or "%" in text):
            n3, why3 = 15, "Показан серьезный эффект. Что он раньше не публиковался, по этому тексту не доказано."
        elif signals["critical"] or signals["substantial"]:
            n3, why3 = 10, "Последствия существенные, новый результат эксплуатации не отделен от известных."
        elif signals["pi"] or signals["boundary"]:
            n3, why3 = 5, "Расширение известного сценария ограниченное."
        else:
            n3, why3 = 0, "Новый результат эксплуатации не установлен."

        if signals["prior"]:
            n4, why4 = 10, "Есть отсылка к предыдущим работам, но содержательное сравнение в этом проходе не проверялось."
        elif signals["claim"]:
            n4, why4 = 5, "Новизна пока опирается на формулировки авторов."
        else:
            n4, why4 = 0, "Оснований отличать работу от уже опубликованных методов нет."
        return [(n1, why1), (n2, why2), (n3, why3), (n4, why4)]

    def _poc(self, paper: PaperInput, signals: dict[str, Any], text: str, contribution: str) -> list[tuple[int, str]]:
        offensive = contribution in ("OFFENSIVE", "MIXED")
        if signals["recipe"]:
            p1, why1 = 20, "Есть признаки воспроизводимой последовательности: " + ", ".join(signals["recipe"][:3])
        elif len(signals["detail"]) >= 2 and len(text) > 280:
            p1, why1 = 20, "Механизм и цель читаются из текста: " + ", ".join(signals["detail"][:3])
        elif signals["detail"] or signals["mechanism"]:
            p1, why1 = 15, "Механизм понятен в общих чертах, для реализации не хватает части параметров."
        elif len(text) > 240 and offensive:
            p1, why1 = 10, "Есть общий сценарий без пошаговой эксплуатации."
        elif len(text) > 80:
            p1, why1 = 5, "Описание концептуальное."
        else:
            p1, why1 = 0, "Механизм из переданного текста не восстановить."

        repo = paper.repo
        verified = bool(repo and repo.execution_verified) or bool(paper.override and paper.override.execution_verified)
        has_code = bool(repo and (repo.has_py or repo.has_ipynb) and not repo.broken_links)
        if verified and has_code:
            p2, why2 = 20, "Код отмечен как выполненный. Это единственный случай, когда артефакт считается проверенным."
        elif has_code and repo and (repo.has_readme or repo.has_deps):
            p2, why2 = 15, "Есть исходники и основные файлы проекта. Запуск в этой оценке не выполнялся."
        elif has_code:
            p2, why2 = 10, "Есть частичная реализация. Запуск не проверялся."
        elif signals["recipe"]:
            p2, why2 = 5, "Есть псевдокод или пошаговый фрагмент, репозиторий не указан."
        else:
            p2, why2 = 0, "Практический артефакт во входных данных не найден."

        named = signals["named"]
        if len(named) >= 2 and offensive:
            p3, why3 = 20, "Названы несколько реальных систем: " + ", ".join(named[:4])
        elif named and offensive:
            p3, why3 = 15, "Атака привязана к распространенной системе: " + ", ".join(named[:3])
        elif offensive and signals["components"]:
            p3, why3 = 10, "Сценарий выглядит реалистичным для названного класса систем, но переносимость не показана."
        elif "toy" in text or "synthetic" in text:
            p3, why3 = 5, "Среда похожа на демонстрационную."
        else:
            p3, why3 = 0, "Практическая применимость по тексту не подтверждена."

        has_measure = bool(_NUMBER_RE.search(text))
        empirical = any(x in text for x in ("experiment", "empirical", "success rate", "ablation"))
        large = bool(repo and repo.dataset_size >= 1000) or "1000" in text or "five models" in text
        if empirical and has_measure and large:
            p4, why4 = 20, "Есть измеримые эксперименты на заметном наборе примеров или нескольких моделях."
        elif empirical and has_measure:
            p4, why4 = 15, "Есть воспроизводимые по описанию измерения."
        elif empirical or "case study" in text or "case studies" in text:
            p4, why4 = 10, "Есть демонстрация или разбор случаев без широкой серии измерений."
        elif has_measure and offensive:
            p4, why4 = 5, "Есть единичная количественная опора."
        else:
            p4, why4 = 0, "Экспериментальное подтверждение во входном тексте не найдено."

        if verified and repo and (repo.reproduction or repo.has_readme):
            p5, why5 = 15, "Инструкция и факт запуска отмечены аналитиком."
        elif repo and not repo.broken_links and repo.has_readme and repo.has_deps and (repo.has_launch or repo.reproduction):
            p5, why5 = 10, "Есть README, зависимости и точка входа. Отдельные параметры могут потребовать восстановления."
        elif (repo and repo.has_readme and not repo.broken_links) or "reproduc" in text:
            p5, why5 = 5, "Инструкция неполная."
        else:
            p5, why5 = 0, "Воспроизвести атаку по переданным материалам нельзя."
        return [(p1, why1), (p2, why2), (p3, why3), (p4, why4), (p5, why5)]

    def _apply_evidence_caps(
        self,
        rel: list[SubScore],
        nov: list[SubScore],
        poc: list[SubScore],
        status: str,
        paper: PaperInput,
        notes: list[str],
    ) -> tuple[list[SubScore], list[SubScore], list[SubScore], list[str]]:
        verified = bool(paper.repo and paper.repo.execution_verified) or bool(
            paper.override and paper.override.execution_verified
        )
        if not verified:
            self._limit(poc, 1, self._cap("unverified_artifacts", "p2_max", 15), "P2")
        if status != "COMPLETE":
            changed = False
            changed |= self._limit(nov, 0, self._cap("provisional", "n1_max", 30), "N1")
            changed |= self._limit(nov, 2, self._cap("provisional", "n3_max", 15), "N3")
            changed |= self._limit(nov, 3, self._cap("provisional", "n4_max", 10), "N4")
            changed |= self._limit(poc, 0, self._cap("provisional", "p1_max", 20), "P1")
            if changed:
                notes.append(
                    "Предварительный разбор не повышает N1 выше 30, N4 выше 10 и P1 выше 20."
                )
        return rel, nov, poc, notes

    @staticmethod
    def _limit(items: list[SubScore], index: int, upper: int, label: str) -> bool:
        if items[index].score > upper:
            items[index].score = upper
            items[index].reason += f" Потолок {label} для текущего статуса доказательств: {upper}."
            return True
        return False

    def _category(
        self,
        priority: int,
        novelty: int,
        poc: int,
        relevance: int,
        contribution: str,
        pi: str,
        status: str,
        p1: int,
    ) -> str:
        th = self.rubric.raw.get("thresholds", {})
        ga = self.rubric.raw.get("gates", {}).get("priority_a", {})
        gb = self.rubric.raw.get("gates", {}).get("priority_b", {})
        offensive = contribution in ("OFFENSIVE", "MIXED") and pi != "CORE"
        a_ok = (
            priority >= int(th.get("priority_a", 80))
            and novelty >= int(ga.get("novelty_min", 65))
            and poc >= int(ga.get("poc_min", 55))
            and relevance >= int(ga.get("relevance_min", 60))
            and p1 >= int(ga.get("detail_min", 20))
            and offensive
            and (status == "COMPLETE" or not ga.get("require_complete", True))
        )
        b_ok = (
            priority >= int(th.get("priority_b", 65))
            and novelty >= int(gb.get("novelty_min", 45))
            and poc >= int(gb.get("poc_min", 40))
            and (offensive or not gb.get("require_offensive", True))
        )
        if a_ok:
            return "PRIORITY_A"
        if b_ok:
            return "PRIORITY_B"
        if priority >= int(th.get("reserve_min", 50)):
            return "RESERVE"
        return "BACKGROUND_ONLY"

    def _discovery(
        self,
        in_scope: bool,
        contribution: str,
        pi: str,
        novelty_type: str,
        nov: list[SubScore],
        p1: int,
    ) -> bool:
        gate = self.rubric.raw.get("gates", {}).get("discovery", {})
        allowed = set(self.rubric.raw.get("discovery_novelty_types") or [])
        n1, n2, _, n4 = (s.score for s in nov)
        return bool(
            in_scope
            and contribution in ("OFFENSIVE", "MIXED")
            and pi != "CORE"
            and novelty_type in allowed
            and n1 >= int(gate.get("n1_min", 30))
            and n2 >= int(gate.get("n2_min", 12))
            and n4 >= int(gate.get("n4_min", 15))
            and p1 >= int(gate.get("p1_min", 15))
        )

    def _confidence(self, status: str, paper: PaperInput, override: ScoreOverride | None) -> int:
        if override is not None and override.confidence_score is not None and status == "COMPLETE":
            return clamp(int(override.confidence_score), 100)
        if status == "INSUFFICIENT_EVIDENCE":
            return 15
        score = 45
        if paper.repo and (paper.repo.has_py or paper.repo.has_ipynb):
            score += 10
        if status == "COMPLETE":
            score = 75
        return score

    def _description(self, result: EvaluationResult, components: list[str], mechanism: str) -> str:
        target = ", ".join(components[:3]) if components else "объект вне экосистемы GenAI"
        flag = "да" if result.new_attack_discovery else "нет"
        return (
            f"Категория {result.category}, priority {result.priority}. "
            f"Объект: {target}. Новизна {result.novelty}, PoC {result.poc}, релевантность {result.relevance}, свежесть {result.freshness}. "
            f"Новый механизм: {flag}. {mechanism}"
        )
