from fastapi import APIRouter, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from src.db import engine
from src.models.responses import RecommendResponse

router = APIRouter(prefix="/api", tags=["recommend"])

# ── Haversine SQL (미터) ──────────────────────────────────────
_HAVERSINE = """
    6371000 * acos(
        LEAST(1.0,
            cos(radians(:lat)) * cos(radians(latitude))
            * cos(radians(longitude) - radians(:lng))
            + sin(radians(:lat)) * sin(radians(latitude))
        )
    )
"""
# ── Request 모델 ──────────────────────────────────────────────
class RecommendRequest(BaseModel):
    # 필터 조건
    min_deposit: int = Field(0, description="최소 보증금 (만원)")
    max_deposit: int = Field(50000, description="최대 보증금 (만원)")
    min_rent: int = Field(0, description="최소 월세 (만원)")
    max_rent: int = Field(500, description="최대 월세 (만원)")

    # 가중치 (0~10, 합계 자유)
    w_transit: float = Field(5, ge=0, le=10, description="교통 가중치")
    w_facility: float = Field(5, ge=0, le=10, description="시설 가중치")
    w_safety: float = Field(5, ge=0, le=10, description="안전 가중치")

    # 유해시설 제외 반경 (미터)
    harmful_radius: int = Field(300, ge=0, le=2000, description="유해시설 제외 반경(m)")

    # 결과 수
    limit: int = Field(20, ge=1, le=100)


# ── 점수 계산 헬퍼 ────────────────────────────────────────────

def _calc_transit_score(conn, lat: float, lng: float, radius: int = 1000) -> dict:
    """교통 점수: 지하철역 + 버스정류장 (개수 & 최근접 거리)"""
    subway = conn.execute(text(f"""
        SELECT COUNT(*) AS cnt,
               COALESCE(MIN({_HAVERSINE}), 99999) AS nearest_m
        FROM subway_stations
        WHERE latitude IS NOT NULL
          AND {_HAVERSINE} <= :radius
    """), {"lat": lat, "lng": lng, "radius": radius}).mappings().first()

    bus = conn.execute(text(f"""
        SELECT COUNT(*) AS cnt,
               COALESCE(MIN({_HAVERSINE}), 99999) AS nearest_m
        FROM bus_stops
        WHERE latitude IS NOT NULL
          AND {_HAVERSINE} <= :radius
    """), {"lat": lat, "lng": lng, "radius": radius}).mappings().first()

    subway_cnt = int(subway["cnt"])
    bus_cnt = int(bus["cnt"])
    nearest_subway = float(subway["nearest_m"])
    nearest_bus = float(bus["nearest_m"])

    # 점수 산출 (0~100)
    # 거리 점수: 가까울수록 높음 (500m 이내 만점, 1000m 0점)
    dist_score_sub = max(0, min(100, (1000 - nearest_subway) / 1000 * 100))
    dist_score_bus = max(0, min(100, (1000 - nearest_bus) / 1000 * 100))

    # 개수 점수: 지하철 3개 이상 만점, 버스 10개 이상 만점
    cnt_score_sub = min(100, subway_cnt / 3 * 100)
    cnt_score_bus = min(100, bus_cnt / 10 * 100)

    # 지하철 60% + 버스 40% (지하철 가중치 더 높음)
    score = 0.6 * (dist_score_sub * 0.5 + cnt_score_sub * 0.5) + \
            0.4 * (dist_score_bus * 0.5 + cnt_score_bus * 0.5)

    return {"score": round(score, 2), "nearest_subway_m": nearest_subway, "nearest_bus_m": nearest_bus}


def _calc_facility_score(conn, lat: float, lng: float, radius: int = 500) -> float:
    """시설 점수: 편의점 인접도"""
    row = conn.execute(text(f"""
        SELECT COUNT(*) AS cnt,
               COALESCE(MIN({_HAVERSINE}), 99999) AS nearest_m
        FROM convenience_stores
        WHERE latitude IS NOT NULL
          AND {_HAVERSINE} <= :radius
    """), {"lat": lat, "lng": lng, "radius": radius}).mappings().first()

    cnt = int(row["cnt"])
    nearest = float(row["nearest_m"])

    # 거리 점수: 200m 이내 만점, 500m 0점
    dist_score = max(0, min(100, (500 - nearest) / 500 * 100))
    # 개수 점수: 5개 이상 만점
    cnt_score = min(100, cnt / 5 * 100)

    return round(dist_score * 0.6 + cnt_score * 0.4, 2)


def _calc_safety_score(conn, lat: float, lng: float, radius: int = 1000) -> float:
    """안전 점수: 파출소/지구대 + CCTV 인접도"""
    # 파출소/지구대
    police = conn.execute(text(f"""
        SELECT COUNT(*) AS cnt,
               COALESCE(MIN({_HAVERSINE}), 99999) AS nearest_m
        FROM facilities
        WHERE is_harmful = false
          AND latitude IS NOT NULL
          AND {_HAVERSINE} <= :radius
    """), {"lat": lat, "lng": lng, "radius": radius}).mappings().first()

    # CCTV
    cctv = conn.execute(text(f"""
        SELECT COUNT(*) AS cnt
        FROM cctv
        WHERE latitude IS NOT NULL
          AND {_HAVERSINE} <= :radius
    """), {"lat": lat, "lng": lng, "radius": radius}).mappings().first()

    police_cnt = int(police["cnt"])
    police_nearest = float(police["nearest_m"])
    cctv_cnt = int(cctv["cnt"])

    # 파출소 거리 점수: 500m 이내 만점, 1000m 0점
    police_dist = max(0, min(100, (1000 - police_nearest) / 1000 * 100))
    # 파출소 개수 점수: 2개 이상 만점
    police_cnt_score = min(100, police_cnt / 2 * 100)
    # CCTV 개수 점수: 10개 이상 만점
    cctv_score = min(100, cctv_cnt / 10 * 100)

    # 파출소 50% + CCTV 50%
    return round(0.5 * (police_dist * 0.5 + police_cnt_score * 0.5) + 0.5 * cctv_score, 2)


def _is_near_harmful(conn, lat: float, lng: float, radius: int) -> bool:
    """유해시설 반경 내 존재 여부"""
    if radius <= 0:
        return False
    row = conn.execute(text(f"""
        SELECT COUNT(*) AS cnt
        FROM facilities
        WHERE is_harmful = true
          AND latitude IS NOT NULL
          AND {_HAVERSINE} <= :radius
    """), {"lat": lat, "lng": lng, "radius": radius}).mappings().first()
    return int(row["cnt"]) > 0


# ── API 엔드포인트 ────────────────────────────────────────────

@router.post("/recommend", response_model=RecommendResponse)
def recommend(req: RecommendRequest):
    # 1) 가중치 정규화
    w_sum = req.w_transit + req.w_facility + req.w_safety
    if w_sum == 0:
        w_sum = 1
    wt = req.w_transit / w_sum
    wf = req.w_facility / w_sum
    ws = req.w_safety / w_sum

    with engine.connect() as conn:
        # 2) 보증금/월세 필터링
        rows = conn.execute(text("""
            SELECT id, title, address, deposit, monthly_rent,
                   trade_type, exclusive_area, floor, build_year,
                   latitude, longitude
            FROM properties
            WHERE latitude IS NOT NULL
              AND deposit BETWEEN :min_dep AND :max_dep
              AND monthly_rent BETWEEN :min_rent AND :max_rent
            ORDER BY id
        """), {
            "min_dep": req.min_deposit, "max_dep": req.max_deposit,
            "min_rent": req.min_rent, "max_rent": req.max_rent,
        }).mappings().all()

        # 3) 각 매물 점수 계산
        scored = []
        for r in rows:
            lat, lng = float(r["latitude"]), float(r["longitude"])

            # 유해시설 근처 제외
            if _is_near_harmful(conn, lat, lng, req.harmful_radius):
                continue

            transit = _calc_transit_score(conn, lat, lng)
            facility = _calc_facility_score(conn, lat, lng)
            safety = _calc_safety_score(conn, lat, lng)

            total = round(
                wt * transit["score"] + wf * facility + ws * safety, 2
            )

            scored.append({
                "id": r["id"],
                "title": r["title"],
                "address": r["address"],
                "deposit": r["deposit"],
                "monthly_rent": r["monthly_rent"],
                "trade_type": r["trade_type"],
                "exclusive_area": r["exclusive_area"],
                "floor": r["floor"],
                "build_year": r["build_year"],
                "latitude": lat,
                "longitude": lng,
                "total_score": total,
                "scores": {
                    "transit": transit["score"],
                    "facility": facility,
                    "safety": safety,
                },
                "nearest_subway_m": transit["nearest_subway_m"],
                "nearest_bus_m": transit["nearest_bus_m"],
            })

    # 4) 점수 내림차순 정렬 + limit
    scored.sort(key=lambda x: x["total_score"], reverse=True)
    scored = scored[: req.limit]

    return {
        "total": len(scored),
        "weights": {"transit": wt, "facility": wf, "safety": ws},
        "items": scored,
    }
