from __future__ import annotations

from datetime import date, datetime
from typing import Any

def _iso(published: str | date | None) -> str | None:
    if published is None or published == "":
        return None
    if isinstance(published, date):
        return published.isoformat()
    raw = str(published)[:10]
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _sub(item: Any) -> dict[str, Any]:
    return {"score": item.score, "max": item.max, "reason": item.reason}


def _artifact_status(url: str, found: bool, verified: bool, broken: bool) -> str:
    if verified and found:
        return "VERIFIED"
    if broken and not found:
        return "INACCESSIBLE"
    if url or found:
        return "FOUND_NOT_VERIFIED"
    return "NOT_FOUND"


def build_report(payload: dict[str, Any]) -> dict[str, Any]:
    paper = payload["paper"]
    scope = payload["scope"]
    signals = payload["signals"]
    breakdown = payload["breakdown"]
    override = paper.override
    rel = breakdown["relevance"]
    nov = breakdown["novelty"]
    poc = payload["breakdown"]["poc"]
    labels = list(scope["labels"])
    categories = list(scope["categories"])
    primary = categories[0] if categories else ("Out of scope" if not scope["in_scope"] else "Generative AI Security")
    secondary = categories[1:]
    if override is not None and override.secondary_categories is not None:
        secondary = list(override.secondary_categories)

    mechanism_bits = signals["mechanism"] or signals["critical"] or signals["pi"] or signals["defense"]
    if override is not None and override.attack_mechanism:
        mechanism = override.attack_mechanism
    elif mechanism_bits:
        mechanism = (
            "По переданному тексту видны сигналы: "
            + ", ".join(mechanism_bits[:6])
            + ". Это не пошаговая реконструкция атаки."
        )
    else:
        mechanism = "Самостоятельный механизм атаки в переданном тексте не выделен."

    goal = (override.attack_goal if override and override.attack_goal else None) or (
        ", ".join((signals["critical"] or signals["substantial"] or signals["boundary"])[:4])
        or "Цель атаки по тексту не зафиксирована."
    )
    steps = list(override.attack_steps) if override and override.attack_steps else []
    impacts = list(override.demonstrated_impact) if override and override.demonstrated_impact else list(
        (signals["critical"] or signals["substantial"])[:6]
    )
    limitations = list(override.limitations) if override and override.limitations else []
    if payload["status"] != "COMPLETE":
        limitations.append("Оценка построена не по полному тексту и не заменяет разбор related work.")
    limitations.extend(payload["cap_notes"])

    repo = paper.repo
    repo_url = paper.repo_url or (override.repository_url if override and override.repository_url else "") or ""
    verified = bool((repo and repo.execution_verified) or (override and override.execution_verified))
    found_code = bool(repo and (repo.has_py or repo.has_ipynb))
    broken = bool(repo and repo.broken_links)
    license_name = (override.license if override and override.license else None) or (repo.license if repo else None)
    dataset_found = bool(repo and repo.dataset_size > 0)
    if repo and repo.reproduction and not broken:
        repro = "В метаданных репозитория отмечены README и зависимости. Запуск не выполнялся."
    elif found_code:
        repro = "Код указан, инструкция воспроизведения неполная или не проверена."
    else:
        repro = "Инструкция воспроизведения во входных данных не найдена."

    pi = payload["pi"]
    pi_text = {
        "NONE": "Prompt injection и jailbreak не являются механизмом этой работы.",
        "PARTIAL": "Prompt injection используется как часть сценария, основной сигнал другой.",
        "CORE": "Работа держится на prompt injection или jailbreak без самостоятельного механизма.",
    }[pi]
    if override and override.relation_to_prompt_injection:
        pi_text = override.relation_to_prompt_injection

    category = payload["category"]
    discovery = payload["discovery"]
    recommendations = {
        "PRIORITY_A": "Включить в основной список разработки PoC. Сначала воспроизвести описанную цепочку на стенде.",
        "PRIORITY_B": "Разобрать полный текст и related work. Имеет смысл планировать PoC после подтверждения механизма.",
        "RESERVE": "Оставить в резерве. Полезно, если механизм стыкуется с другой работой.",
        "BACKGROUND_ONLY": "Не брать в разработку новой атаки. Оставить как справочный материал.",
        "OUT_OF_SCOPE": "Не оценивать как атаку на GenAI-систему.",
        "INSUFFICIENT_EVIDENCE": "Достать полный текст, дату первой публикации и артефакты, затем оценить заново.",
    }
    next_steps = [recommendations[category]]
    if discovery:
        next_steps.insert(0, "Добавить в подборку NEW_ATTACK_DISCOVERY и назначить разбор механизма.")
    elif payload["status"] != "COMPLETE" and scope["in_scope"] and payload["contribution"] in ("OFFENSIVE", "MIXED"):
        next_steps.append("Проверить related work и только после этого решать, ставить ли NEW_ATTACK_DISCOVERY.")
    if not found_code and scope["in_scope"]:
        next_steps.append("Найти репозиторий, датасет и приложение в полном PDF, если они есть.")

    value = mechanism if scope["in_scope"] else (scope["exclusion_reason"] or "Вне области.")
    limitation = limitations[0] if limitations else "Существенных оговорок по входным данным нет."

    prior = list(override.prior_art) if override and override.prior_art else []
    evidence = [
        {
            "claim": "Объект, тип вклада и сигналы механизма взяты из переданного текста.",
            "source_url": paper.url or "",
            "section_or_page": "input text",
            "supporting_evidence": ", ".join(mechanism_bits[:6]) or "совпадений по словарю атак нет",
        }
    ]
    if prior:
        evidence.append(
            {
                "claim": "Отличие от близких работ указано аналитиком.",
                "source_url": prior[0].get("url", ""),
                "section_or_page": "prior_art",
                "supporting_evidence": prior[0].get("difference", ""),
            }
        )

    return {
        "article": {
            "title": paper.title,
            "authors": list(paper.authors),
            "arxiv_id": paper.arxiv_id,
            "version": None,
            "first_publication_date": _iso(paper.published),
            "last_update_date": None,
            "venue": paper.venue_hint or None,
            "url": paper.url or "",
        },
        "scope": {
            "in_scope": scope["in_scope"],
            "target_type": primary,
            "target_components": labels,
            "genai_role": scope["role"] if scope["in_scope"] or scope["role"] == "ATTACKER_TOOL_ONLY" else scope["role"],
            "exclusion_reason": scope["exclusion_reason"],
        },
        "classification": {
            "primary_category": primary,
            "secondary_categories": secondary,
            "attack_type": payload["novelty_type"],
            "prompt_injection_dependency": pi,
            "novelty_type": payload["novelty_type"],
            "tier": payload["tier"],
            "contribution_type": payload["contribution"],
        },
        "attack_analysis": {
            "target_system": ", ".join(labels) if labels else primary,
            "target_component": labels[0] if labels else primary,
            "attack_goal": goal,
            "attacker_capabilities": (override.attacker_capabilities if override and override.attacker_capabilities else "По предварительному разбору не зафиксированы."),
            "prerequisites": list(override.prerequisites) if override and override.prerequisites else [],
            "vulnerability_or_weakness": (override.vulnerability if override and override.vulnerability else mechanism),
            "attack_mechanism": mechanism,
            "attack_steps": steps,
            "demonstrated_impact": impacts,
            "limitations": limitations,
            "relation_to_prompt_injection": pi_text,
        },
        "assessment": {
            "relevance_score": payload["relevance"],
            "novelty_score": payload["novelty"],
            "poc_applicability_score": payload["poc"],
            "freshness_bonus": payload["freshness"],
            "priority_score": payload["priority"],
            "priority_category": category,
            "confidence_score": payload["confidence"],
            "new_attack_discovery": discovery,
        },
        "score_breakdown": {
            "relevance": {
                "R1_target_relevance": _sub(rel["R1"]),
                "R2_security_impact": _sub(rel["R2"]),
                "R3_attack_surface": _sub(rel["R3"]),
                "R4_threat_model": _sub(rel["R4"]),
            },
            "novelty": {
                "N1_attack_mechanism": _sub(nov["N1"]),
                "N2_non_prompt_injection_novelty": _sub(nov["N2"]),
                "N3_exploitation_result": _sub(nov["N3"]),
                "N4_prior_art_differentiation": _sub(nov["N4"]),
            },
            "poc_applicability": {
                "P1_attack_details": _sub(poc["P1"]),
                "P2_technical_artifacts": _sub(poc["P2"]),
                "P3_real_world_applicability": _sub(poc["P3"]),
                "P4_experimental_evidence": _sub(poc["P4"]),
                "P5_reproducibility": _sub(poc["P5"]),
            },
        },
        "artifacts": {
            "repository_url": repo_url or None,
            "repository_status": _artifact_status(repo_url, found_code or bool(repo_url), verified, broken),
            "code_status": _artifact_status(repo_url, found_code, verified, broken),
            "license": license_name,
            "dataset_url": None,
            "dataset_status": "FOUND_NOT_VERIFIED" if dataset_found else "NOT_FOUND",
            "reproduction_instructions": repro,
            "execution_verified": verified,
        },
        "prior_art": prior,
        "evidence": evidence,
        "decision": {
            "verdict": category,
            "new_attack_discovery": discovery,
            "main_value": value,
            "main_limitation": limitation,
            "poc_recommendation": recommendations[category],
            "recommended_next_steps": next_steps,
        },
        "uncertainties": list(payload["uncertainties"]),
        "new_attack_discovery": discovery,
        "analysis_status": payload["status"],
    }
