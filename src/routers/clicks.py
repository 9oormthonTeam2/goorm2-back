"""
클릭 기반 매물 추천
  POST /api/clicks           — 클릭 이벤트 수집
  GET  /api/recommendations  — 유사도 기반 추천
"""
from collections import Counter
from itertools import combinations

import numpy as np
from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import text

from src.db import engine
from src.es import es, PROPERTIES_INDEX, ES_AVAILABLE
from src.models.responses import SimilarRecommendItem, SimilarRecommendResponse

router = APIRouter(prefix="/api", tags=["clicks"])

SIMILARITY_THRESHOLD = 0.7   # 선호 패턴 수렴 임계값


# ── click_events 테이블 초기화 (app.py lifespan에서 호출) ─────
def ensure_click_events_table():
    with engine.connect() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS click_events (
                id          SERIAL PRIMARY KEY,
                session_id  TEXT        NOT NULL,
                property_id INTEGER     NOT NULL REFERENCES properties(id),
                clicked_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS idx_click_events_session
            ON click_events (session_id, clicked_at DESC)
        """))
        conn.commit()


# ── Request 모델 ─────────────────────────────────────────────
class ClickRequest(BaseModel):
    session_id: str
    property_id: int


# ── 유틸 ─────────────────────────────────────────────────────
def _cosine_sim(v1, v2) -> float:
    a, b = np.array(v1, dtype=float), np.array(v2, dtype=float)
    denom = np.linalg.norm(a) * np.linalg.norm(b)
    return float(np.dot(a, b) / denom) if denom > 0 else 0.0


def _time_weight(clicked_at) -> float:
    """클릭 시각 → 시간 감쇠 가중치 (1h=1.0 / 1d=0.5 / 이후=0.2)"""
    from datetime import datetime, timezone
    if hasattr(clicked_at, "tzinfo") and clicked_at.tzinfo is None:
        clicked_at = clicked_at.replace(tzinfo=timezone.utc)
    hours = (datetime.now(timezone.utc) - clicked_at).total_seconds() / 3600
    if hours <= 1:
        return 1.0
    elif hours <= 24:
        return 0.5
    return 0.2


# ── 클릭 패턴 분석 ───────────────────────────────────────────
def _analyze_preferences(docs: dict, property_ids: list) -> dict:
    """클릭한 매물들의 특성 평균을 계산해 선호 신호 추출"""
    clicked = [docs[pid] for pid in property_ids if pid in docs]
    if not clicked:
        return {}

    def avg(key):
        vals = [c[key] for c in clicked if c.get(key) is not None]
        return sum(vals) / len(vals) if vals else None

    # 역 빈도
    station_counter = Counter(
        c["nearest_station"] for c in clicked if c.get("nearest_station")
    )
    preferred_station = station_counter.most_common(1)[0][0] if station_counter else None

    # 보증금/월세 범위 — 값들이 유사할 때만 (max ≤ min * 2) 범위 표시
    def _price_range(vals):
        if not vals:
            return None
        lo, hi = min(vals), max(vals)
        if lo <= 0 or hi > lo * 2:   # 편차가 2배 이상이면 패턴 없음
            return None
        return (lo, hi)

    deposit_vals  = [c["deposit"]       for c in clicked if c.get("deposit")       is not None]
    rent_vals     = [c["monthly_rent"]  for c in clicked if c.get("monthly_rent")  is not None]

    deposit_range = _price_range(deposit_vals)
    rent_range    = _price_range(rent_vals)

    return {
        "preferred_station":  preferred_station,
        "avg_score_facility": avg("score_facility"),   # 편의점 접근성
        "avg_score_safety":   avg("score_safety"),     # 안전 점수
        "avg_score_harmful":  avg("score_harmful"),    # 유해시설 없는 정도
        "avg_building_age":   avg("building_age"),     # 건물 연식 (낮을수록 신축)
        "avg_deposit":        avg("deposit"),
        "avg_monthly_rent":   avg("monthly_rent"),
        "deposit_range":      deposit_range,
        "rent_range":         rent_range,
        "property_types":     list({c["property_type"] for c in clicked if c.get("property_type")}),
    }


# ── 금액 범위 → 표시 문자열 ────────────────────────────────────
def _format_price_range(lo: int, hi: int, unit: str) -> str:
    """만원 단위 정수를 '500만원대' 또는 '500~1,000만원대' 형식으로 변환"""
    def _label(v: int) -> str:
        if v >= 10000:
            return f"{v // 10000}억"
        return f"{round(v / 500) * 500:,}만원"

    if lo == hi:
        return f"{unit} {_label(lo)}대"
    return f"{unit} {_label(lo)}~{_label(hi)}대"


# ── 한 줄 코멘트 생성 (정형화된 포맷) ────────────────────────
def _generate_comment(prefs: dict, items: list) -> str:
    """
    포맷: '최근 사용자님이 관심있게 보시는 [보증금/월세 범위,] {1순위 특성} 매물 찾아왔어요!'
    - 보증금/월세 패턴이 있으면 앞에 붙임
    - 위치/환경 특성은 1순위 하나만 표시
    """
    # 보증금/월세 prefix
    price_parts = []
    deposit_range = prefs.get("deposit_range")
    if deposit_range:
        lo, hi = deposit_range
        price_parts.append(_format_price_range(lo, hi, "보증금"))

    rent_range = prefs.get("rent_range")
    if rent_range:
        lo, hi = rent_range
        price_parts.append(_format_price_range(lo, hi, "월세"))

    # 위치/환경 특성 1순위
    top_feature = None

    station = prefs.get("preferred_station")
    if station:
        top_feature = f"{station} 근처"
    elif (prefs.get("avg_score_facility") or 0) >= 65:
        top_feature = "편의점 근처"
    elif (prefs.get("avg_score_safety") or 0) >= 65:
        top_feature = "안전한 동네"
    elif (prefs.get("avg_score_harmful") or 0) >= 0.7:
        top_feature = "유해시설 없는 동네"
    elif prefs.get("avg_building_age") is not None and prefs["avg_building_age"] <= 10:
        top_feature = "신축 건물"
    else:
        ptypes = prefs.get("property_types", [])
        if len(ptypes) == 1:
            top_feature = ptypes[0]

    parts = price_parts + ([top_feature] if top_feature else [])

    if not parts:
        return "최근 사용자님이 관심있게 보시는 다양한 조건의 매물 찾아왔어요!"

    return f"최근 사용자님이 관심있게 보시는 {', '.join(parts)} 매물 찾아왔어요!"


# ── POST /api/clicks ─────────────────────────────────────────
@router.post("/clicks", status_code=201)
def record_click(req: ClickRequest):
    """매물 클릭 이벤트 저장"""
    with engine.connect() as conn:
        conn.execute(text("""
            INSERT INTO click_events (session_id, property_id)
            VALUES (:session_id, :property_id)
        """), {"session_id": req.session_id, "property_id": req.property_id})
        conn.commit()
    return {"ok": True}


# ── GET /api/recommendations ─────────────────────────────────
@router.get("/recommendations", response_model=SimilarRecommendResponse)
def get_recommendations(session_id: str, limit: int = 10):
    """클릭 이력 기반 유사 매물 추천"""

    # 1. 클릭 이력 조회
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT property_id, clicked_at
            FROM click_events
            WHERE session_id = :sid
            ORDER BY clicked_at DESC
        """), {"sid": session_id}).mappings().all()

    if len(rows) < 2:
        return SimilarRecommendResponse(status="need_more_clicks", items=[])

    if not ES_AVAILABLE:
        return SimilarRecommendResponse(status="es_unavailable", items=[])

    property_ids = [r["property_id"] for r in rows]
    clicked_ats  = [r["clicked_at"]  for r in rows]

    # 2. ES에서 feature_vec + nearest_station 조회
    es_result = es.mget(
        index=PROPERTIES_INDEX,
        body={"ids": [str(pid) for pid in property_ids]},
    )
    docs = {
        int(d["_id"]): d["_source"]
        for d in es_result["docs"]
        if d.get("found") and d["_source"].get("feature_vec")
    }

    if len(docs) < 2:
        return SimilarRecommendResponse(status="need_more_clicks", items=[])

    # 3. 매물 간 평균 코사인 유사도 계산
    vecs = [docs[pid]["feature_vec"] for pid in property_ids if pid in docs]
    pairs = list(combinations(vecs, 2))
    avg_sim = sum(_cosine_sim(a, b) for a, b in pairs) / len(pairs)

    if avg_sim < SIMILARITY_THRESHOLD:
        return SimilarRecommendResponse(
            status="low_similarity",
            avg_similarity=round(avg_sim, 3),
            items=[],
        )

    # 4a. 시간 가중 평균 → 사용자 프로필 벡터
    weights, weighted_vecs = [], []
    for pid, ca in zip(property_ids, clicked_ats):
        if pid not in docs:
            continue
        w = _time_weight(ca)
        weights.append(w)
        weighted_vecs.append(np.array(docs[pid]["feature_vec"], dtype=float) * w)

    user_profile = (np.sum(weighted_vecs, axis=0) / sum(weights)).tolist()

    # 4b. 클릭 패턴 분석 (역 + 다중 특성)
    prefs = _analyze_preferences(docs, property_ids)
    preferred_station = prefs.get("preferred_station")

    # 5. ES script_score 쿼리
    #    - must_not: 사용자가 한 번이라도 클릭(조회)한 매물은 추천에서 완전 제외
    #    - filter:   preferred_station이 있으면 해당 역 근처로만 한정
    bool_query: dict = {
        "must_not": [{"terms": {"property_id": property_ids}}],
    }
    if preferred_station:
        bool_query["filter"] = [{"term": {"nearest_station": preferred_station}}]

    es_query = {
        "size": limit,
        "query": {
            "script_score": {
                "query": {"bool": bool_query},
                "script": {
                    "source": "cosineSimilarity(params.query_vector, 'feature_vec') + 1.0",
                    "params": {"query_vector": user_profile},
                },
            }
        },
    }
    hits = es.search(index=PROPERTIES_INDEX, body=es_query)["hits"]["hits"]

    if not hits:
        return SimilarRecommendResponse(
            status="ok",
            preferred_station=preferred_station,
            avg_similarity=round(avg_sim, 3),
            items=[],
        )

    # 6. ES 결과 property_id → DB에서 매물 상세 조회 (단일 쿼리)
    hit_ids = [h["_source"]["property_id"] for h in hits]
    score_map = {
        h["_source"]["property_id"]: round(h["_score"] - 1.0, 4)
        for h in hits
    }
    station_map = {
        h["_source"]["property_id"]: h["_source"].get("nearest_station")
        for h in hits
    }

    with engine.connect() as conn:
        db_rows = conn.execute(text("""
            SELECT id, title, address, deposit, monthly_rent,
                   trade_type, exclusive_area, floor, latitude, longitude, url
            FROM properties
            WHERE id = ANY(:ids)
        """), {"ids": hit_ids}).mappings().all()

    db_map = {r["id"]: r for r in db_rows}

    # hit_ids 순서(유사도 내림차순) 유지
    items = [
        SimilarRecommendItem(
            property_id=pid,
            title=db_map[pid]["title"]          if pid in db_map else None,
            address=db_map[pid]["address"]      if pid in db_map else None,
            deposit=db_map[pid]["deposit"]      if pid in db_map else None,
            monthly_rent=db_map[pid]["monthly_rent"] if pid in db_map else None,
            trade_type=db_map[pid]["trade_type"]     if pid in db_map else None,
            exclusive_area=db_map[pid]["exclusive_area"] if pid in db_map else None,
            floor=db_map[pid]["floor"]          if pid in db_map else None,
            latitude=float(db_map[pid]["latitude"]) if pid in db_map and db_map[pid]["latitude"] else None,
            longitude=float(db_map[pid]["longitude"]) if pid in db_map and db_map[pid]["longitude"] else None,
            url=db_map[pid]["url"]              if pid in db_map else None,
            nearest_station=station_map.get(pid),
            similarity_score=score_map[pid],
        )
        for pid in hit_ids
        if pid in db_map
    ]

    # 7. LLM 한 줄 코멘트 생성
    comment = _generate_comment(prefs, items)

    return SimilarRecommendResponse(
        status="ok",
        preferred_station=preferred_station,
        avg_similarity=round(avg_sim, 3),
        comment=comment,
        items=items,
    )
