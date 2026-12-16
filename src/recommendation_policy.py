"""자동 추천에 들어갈 수 있는 마켓의 검증 정책.

가격과 모델 확률을 계산할 수 있다는 사실만으로 추천 자격이 생기지는 않는다.
시간순 외부표본에서 시장 대비 우위를 입증하지 못한 마켓은 화면에는 남기되,
경기별 추천과 오늘의 조합에서는 제외한다.
"""
from __future__ import annotations

import math


# Add a model ID only with a citation to preregistered evidence: settled n >= 300
# and ROI 95% CI lower bound > 0. No model qualified in the 2026-12-16 report.
RECOMMENDATION_ALLOWLIST: frozenset[str] = frozenset()
PASS_EVIDENCE = "docs/research/2026-12-16-market-edge-report.md"


def recommendation_allowed(model_id: object) -> bool:
    return isinstance(model_id, str) and model_id in RECOMMENDATION_ALLOWLIST


def recorded_recommendation_fields(row):
    """Copy only explicitly recorded flags, preserving unmarked historical rows."""
    fields = ("recommendation_status", "automatic_recommendation", "candidate_only",
              "pass_reason", "pass_evidence")
    return {key: row[key] for key in fields if key in row}


def recommendation_fields(model_id: object) -> dict:
    """Mark new records only. Never infer the status of a frozen revision."""
    if recommendation_allowed(model_id):
        return dict(recommendation_status="recommended", automatic_recommendation=True,
                    candidate_only=False)
    reason = ("market_baseline_no_validated_edge" if model_id == "market-baseline-v1"
              else "model_no_validated_edge")
    return dict(recommendation_status="pass", automatic_recommendation=False,
                candidate_only=True, pass_reason=reason, pass_evidence=PASS_EVIDENCE)


PREFERRED_RECOMMENDATION_ODDS = 1.5
# 이전 산출물·브라우저와의 호환용 별칭이다. 이제 1.50은 제외 하한이 아니라
# 1.50 이상 후보를 먼저 쓰고, 없을 때만 저배당 보조 후보를 허용하는 경계다.
MIN_AUTO_RECOMMENDATION_ODDS = PREFERRED_RECOMMENDATION_ODDS
MAX_AUTO_RECOMMENDATION_ODDS = None  # No price-only upper exclusion.

# 역배 조건은 연구·설명용 관찰 신호다. 시간순 외부검증을 통과하기 전에는
# 경기의 운영 선택이나 확률을 바꾸지 않는다.
UPSET_MIN_ODDS = 1.5
UPSET_MAX_ODDS = 3.0
UPSET_MIN_MARKET_PROBABILITY = 0.28
UPSET_MIN_MODEL_PROBABILITY = 0.50
UPSET_MAX_MODEL_PROBABILITY = 0.75
UPSET_MIN_MODEL_GAP = 0.08
UPSET_MAX_MODEL_GAP = 0.25

AUTO_RECOMMENDATION_EXCLUSIONS = {
    "홀짝": "시장 대비 우위가 검증되지 않은 마켓 — 자동 추천 제외",
}


def recommendation_exclusion_reason(market: object) -> str | None:
    """자동 추천에서 제외해야 하는 마켓이면 사용자용 사유를 돌려준다."""
    return AUTO_RECOMMENDATION_EXCLUSIONS.get(str(market or "").strip())


def automatic_selection_exclusion_reason(
    market: object,
    odds: object,
    market_probability: object = None,
    favorite_probability: object = None,
) -> str | None:
    """검증 전 자동 추천에서 제외할 선택지면 사용자용 사유를 돌려준다."""
    reason = recommendation_exclusion_reason(market)
    if reason:
        return reason

    try:
        price = float(odds)
    except (TypeError, ValueError):
        price = None
    if price is None or not math.isfinite(price) or price <= 1.0:
        return "유효한 배당이 없어 자동 추천 제외"

    try:
        probability = float(market_probability)
        favorite = float(favorite_probability)
    except (TypeError, ValueError):
        probability = favorite = None
    if probability is None or not math.isfinite(probability) or not 0.0 < probability < 1.0:
        return "유효한 시장확률이 없어 자동 추천 제외"
    if (
        probability is not None
        and favorite is not None
        and math.isfinite(favorite)
        and probability < favorite - 1e-9
    ):
        return "시장 최유력 선택이 아닌 역배 — 검증 우위가 없어 자동 추천 제외"
    return None


def recommendation_priority(odds: object) -> int:
    """1.50 이상은 1순위, 그 미만의 유효 배당은 보조 추천으로 분류한다."""
    try:
        price = float(odds)
    except (TypeError, ValueError):
        return -1
    if not math.isfinite(price) or price <= 1.0:
        return -1
    return 1 if price >= PREFERRED_RECOMMENDATION_ODDS else 0


def qualified_underdog(
    market: object,
    odds: object,
    market_probability: object,
    favorite_probability: object,
    model_probability: object,
) -> bool:
    """시장과 모델이 크게 다른 연구용 이변 관찰 후보인지 판정한다.

    이 값은 설명과 사전등록 검증 표본 수집에만 사용한다. 운영 선택·적중확률·
    기대수익에는 반영하지 않는다.
    """
    if recommendation_exclusion_reason(market):
        return False
    try:
        price = float(odds)
        probability = float(market_probability)
        favorite = float(favorite_probability)
        model = float(model_probability)
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(value) for value in (price, probability, favorite, model)):
        return False
    gap = model - probability
    return (
        UPSET_MIN_ODDS <= price < UPSET_MAX_ODDS
        and UPSET_MIN_MARKET_PROBABILITY <= probability < favorite - 1e-9
        and UPSET_MIN_MODEL_PROBABILITY <= model <= UPSET_MAX_MODEL_PROBABILITY
        and UPSET_MIN_MODEL_GAP <= gap <= UPSET_MAX_MODEL_GAP
    )


def underdog_score(market_probability: object, model_probability: object) -> float:
    """이변 후보끼리만 정렬하는 진단 점수. 운영 확률로 사용하면 안 된다."""
    try:
        probability = float(market_probability)
        model = float(model_probability)
    except (TypeError, ValueError):
        return float("-inf")
    return model - probability if math.isfinite(model - probability) else float("-inf")


def is_recommendable_market(market: object) -> bool:
    return recommendation_exclusion_reason(market) is None
