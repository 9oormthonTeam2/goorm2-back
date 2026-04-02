from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import text
from src.db import engine
from src.models.responses import RecommendResponse

router = APIRouter(prefix="/api", tags=["recommend"])


# ── Request 모델 ──────────────────────────────────────────────
class RecommendRequest(BaseModel):
    min_deposit: int   = Field(0,     description="최소 보증금 (만원)")
    max_deposit: int   = Field(50000, description="최대 보증금 (만원)")
    min_rent:    int   = Field(0,     description="최소 월세 (만원)")
    max_rent:    int   = Field(500,   description="최대 월세 (만원)")
    w_transit:   float = Field(5, ge=0, le=10, description="교통 가중치")
    w_facility:  float = Field(5, ge=0, le=10, description="시설 가중치")
    w_safety:    float = Field(5, ge=0, le=10, description="안전 가중치")
    harmful_radius: int = Field(300, ge=0, le=2000, description="유해시설 제외 반경(m)")
    limit:       int   = Field(20, ge=1, le=100)


# ── 점수 계산 (신규 매물 대상, 요청 시 지연 계산) ──────────────
def _fill_missing_scores(conn, property_ids: list[int]):
    """점수가 없는 매물에 대해 인프라 점수를 계산하고 DB에 저장"""
    if not property_ids:
        return

    for pid in property_ids:
        row = conn.execute(text(
            "SELECT latitude, longitude FROM properties WHERE id = :id"
        ), {"id": pid}).mappings().first()
        if not row or row["latitude"] is None:
            continue

        lat, lng = float(row["latitude"]), float(row["longitude"])

        # 교통 점수 (지하철 60% + 버스 40%, 반경 1km)
        transit = conn.execute(text("""
            WITH sub AS (
                SELECT COUNT(*) AS cnt,
                       MIN(ST_Distance(geog, ST_SetSRID(ST_MakePoint(:lng,:lat),4326)::geography)) AS nearest
                FROM subway_stations
                WHERE ST_DWithin(geog, ST_SetSRID(ST_MakePoint(:lng,:lat),4326)::geography, 1000)
            ),
            bus AS (
                SELECT COUNT(*) AS cnt,
                       MIN(ST_Distance(geog, ST_SetSRID(ST_MakePoint(:lng,:lat),4326)::geography)) AS nearest
                FROM bus_stops
                WHERE ST_DWithin(geog, ST_SetSRID(ST_MakePoint(:lng,:lat),4326)::geography, 1000)
            )
            SELECT
                sub.cnt AS sub_cnt, COALESCE(sub.nearest, 1000) AS sub_near,
                bus.cnt AS bus_cnt, COALESCE(bus.nearest, 1000) AS bus_near
            FROM sub, bus
        """), {"lat": lat, "lng": lng}).mappings().first()

        sub_score = min(100, transit["sub_cnt"] * 20) * 0.5 + max(0, (1000 - transit["sub_near"]) / 10) * 0.5
        bus_score = min(100, transit["bus_cnt"] * 5)  * 0.5 + max(0, (1000 - transit["bus_near"]) / 10) * 0.5
        score_transit    = round(sub_score * 0.6 + bus_score * 0.4, 2)
        nearest_subway_m = transit["sub_near"] if transit["sub_cnt"] > 0 else None
        nearest_bus_m    = transit["bus_near"] if transit["bus_cnt"] > 0 else None

        # 시설 점수 (편의점, 반경 500m)
        facility = conn.execute(text("""
            SELECT COUNT(*) AS cnt,
                   MIN(ST_Distance(geog, ST_SetSRID(ST_MakePoint(:lng,:lat),4326)::geography)) AS nearest
            FROM convenience_stores
            WHERE ST_DWithin(geog, ST_SetSRID(ST_MakePoint(:lng,:lat),4326)::geography, 500)
        """), {"lat": lat, "lng": lng}).mappings().first()

        fac_near       = facility["nearest"] or 500
        score_facility = round(
            min(100, facility["cnt"] * 20) * 0.5 + max(0, (500 - fac_near) / 5) * 0.5, 2
        )

        # 안전 점수 (파출소 50% + CCTV 50%, 반경 1km)
        police = conn.execute(text("""
            SELECT COUNT(*) AS cnt,
                   MIN(ST_Distance(geog, ST_SetSRID(ST_MakePoint(:lng,:lat),4326)::geography)) AS nearest
            FROM facilities
            WHERE is_harmful = false
              AND ST_DWithin(geog, ST_SetSRID(ST_MakePoint(:lng,:lat),4326)::geography, 1000)
        """), {"lat": lat, "lng": lng}).mappings().first()

        cctv = conn.execute(text("""
            SELECT COUNT(*) AS cnt,
                   MIN(ST_Distance(geog, ST_SetSRID(ST_MakePoint(:lng,:lat),4326)::geography)) AS nearest
            FROM cctv
            WHERE ST_DWithin(geog, ST_SetSRID(ST_MakePoint(:lng,:lat),4326)::geography, 1000)
        """), {"lat": lat, "lng": lng}).mappings().first()

        pol_near   = police["nearest"] or 1000
        cctv_near  = cctv["nearest"]   or 1000
        pol_score  = min(100, police["cnt"] * 25) * 0.5 + max(0, (1000 - pol_near)  / 10) * 0.5
        cctv_score = min(100, cctv["cnt"]   * 2)  * 0.5 + max(0, (1000 - cctv_near) / 10) * 0.5
        score_safety = round(pol_score * 0.5 + cctv_score * 0.5, 2)

        conn.execute(text("""
            UPDATE properties
            SET score_transit    = :st,
                score_facility   = :sf,
                score_safety     = :ss,
                nearest_subway_m = :nsub,
                nearest_bus_m    = :nbus
            WHERE id = :id
        """), {
            "st": score_transit, "sf": score_facility, "ss": score_safety,
            "nsub": nearest_subway_m, "nbus": nearest_bus_m,
            "id": pid,
        })

    conn.commit()


# ── API 엔드포인트 ────────────────────────────────────────────
@router.post("/recommend", response_model=RecommendResponse)
def recommend(req: RecommendRequest):
    # 1) 가중치 정규화
    w_sum = req.w_transit + req.w_facility + req.w_safety or 1
    wt = req.w_transit  / w_sum
    wf = req.w_facility / w_sum
    ws = req.w_safety   / w_sum

    with engine.connect() as conn:
        # 2) 가격 범위 내에 점수 없는 매물 있으면 먼저 계산해서 저장
        null_ids = conn.execute(text("""
            SELECT id FROM properties
            WHERE geog IS NOT NULL
              AND score_transit IS NULL
              AND deposit      BETWEEN :min_dep  AND :max_dep
              AND monthly_rent BETWEEN :min_rent AND :max_rent
        """), {
            "min_dep": req.min_deposit, "max_dep": req.max_deposit,
            "min_rent": req.min_rent,   "max_rent": req.max_rent,
        }).scalars().all()

        if null_ids:
            _fill_missing_scores(conn, list(null_ids))

        # 3) 사전 계산된 점수 조회 + 유해시설 제외
        rows = conn.execute(text("""
            SELECT
                id, title, address, deposit, monthly_rent,
                trade_type, exclusive_area, floor, build_year,
                latitude, longitude,
                score_transit, score_facility, score_safety,
                nearest_subway_m, nearest_bus_m,
                :wt * score_transit + :wf * score_facility + :ws * score_safety AS total_score
            FROM properties
            WHERE geog IS NOT NULL
              AND score_transit IS NOT NULL
              AND deposit      BETWEEN :min_dep  AND :max_dep
              AND monthly_rent BETWEEN :min_rent AND :max_rent
              AND NOT EXISTS (
                  SELECT 1 FROM facilities f
                  WHERE f.is_harmful = true
                    AND f.geog IS NOT NULL
                    AND ST_DWithin(properties.geog, f.geog, :harmful_radius)
              )
            ORDER BY total_score DESC
            LIMIT :limit
        """), {
            "wt": wt, "wf": wf, "ws": ws,
            "min_dep": req.min_deposit, "max_dep": req.max_deposit,
            "min_rent": req.min_rent,   "max_rent": req.max_rent,
            "harmful_radius": req.harmful_radius,
            "limit": req.limit,
        }).mappings().all()

    scored = [
        {
            "id":             r["id"],
            "title":          r["title"],
            "address":        r["address"],
            "deposit":        r["deposit"],
            "monthly_rent":   r["monthly_rent"],
            "trade_type":     r["trade_type"],
            "exclusive_area": r["exclusive_area"],
            "floor":          r["floor"],
            "build_year":     r["build_year"],
            "latitude":       float(r["latitude"]),
            "longitude":      float(r["longitude"]),
            "total_score":    round(float(r["total_score"]), 2),
            "scores": {
                "transit":  float(r["score_transit"]),
                "facility": float(r["score_facility"]),
                "safety":   float(r["score_safety"]),
            },
            "nearest_subway_m": float(r["nearest_subway_m"]) if r["nearest_subway_m"] else None,
            "nearest_bus_m":    float(r["nearest_bus_m"])    if r["nearest_bus_m"]    else None,
        }
        for r in rows
    ]

    return {
        "total": len(scored),
        "weights": {"transit": wt, "facility": wf, "safety": ws},
        "items": scored,
    }
