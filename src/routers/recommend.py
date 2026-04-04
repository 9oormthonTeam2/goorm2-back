from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import text
from src.db import engine
from src.models.responses import RecommendResponse

router = APIRouter(prefix="/api", tags=["recommend"])


# ── Request 모델 ──────────────────────────────────────────────
class RecommendRequest(BaseModel):
    min_deposit: int        = Field(0,     description="최소 보증금 (만원)")
    max_deposit: int        = Field(50000, description="최대 보증금 (만원)")
    min_rent:    int        = Field(0,     description="최소 월세 (만원)")
    max_rent:    int        = Field(500,   description="최대 월세 (만원)")
    w_transit:   float      = Field(5, ge=0, le=10, description="교통 가중치")
    w_facility:  float      = Field(5, ge=0, le=10, description="시설 가중치")
    w_safety:    float      = Field(5, ge=0, le=10, description="안전 가중치")
    harmful_radius: int     = Field(300, ge=0, le=2000, description="유해시설 제외 반경(m)")
    limit:       int        = Field(20, ge=1, le=100)
    property_ids: list[int] = Field(default=[], description="점수를 매길 매물 ID 목록 (비어 있으면 전체 검색)")


# ── API 엔드포인트 ────────────────────────────────────────────
@router.post("/recommend", response_model=RecommendResponse)
def recommend(req: RecommendRequest):
    # 1) 가중치 정규화
    w_sum = req.w_transit + req.w_facility + req.w_safety or 1
    wt = req.w_transit  / w_sum
    wf = req.w_facility / w_sum
    ws = req.w_safety   / w_sum

    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT
                p.id, p.title, p.address, p.deposit, p.monthly_rent,
                p.trade_type, p.exclusive_area, p.floor, p.build_year,
                p.latitude, p.longitude,
                transit.score_transit,
                transit.nearest_subway_m,
                transit.nearest_bus_m,
                fac.score_facility,
                safety.score_safety,
                :wt * transit.score_transit
              + :wf * fac.score_facility
              + :ws * safety.score_safety AS total_score
            FROM properties p
            -- 교통 점수: 지하철 60% + 버스 40%
            LEFT JOIN LATERAL (
                WITH sub AS (
                    SELECT COUNT(*) AS cnt,
                           MIN(ST_Distance(p.geog, s.geog)) AS nearest
                    FROM subway_stations s
                    WHERE ST_DWithin(p.geog, s.geog, 1000)
                ),
                bus AS (
                    SELECT COUNT(*) AS cnt,
                           MIN(ST_Distance(p.geog, b.geog)) AS nearest
                    FROM bus_stops b
                    WHERE ST_DWithin(p.geog, b.geog, 1000)
                )
                SELECT
                    ROUND((
                        (LEAST(100, sub.cnt * 20) * 0.5 + GREATEST(0, (1000 - COALESCE(sub.nearest, 1000)) / 10) * 0.5) * 0.6
                      + (LEAST(100, bus.cnt * 5)  * 0.5 + GREATEST(0, (1000 - COALESCE(bus.nearest,  1000)) / 10) * 0.5) * 0.4
                    )::numeric, 2) AS score_transit,
                    sub.nearest AS nearest_subway_m,
                    bus.nearest AS nearest_bus_m
                FROM sub, bus
            ) transit ON true
            -- 시설 점수: 편의점 반경 500m
            LEFT JOIN LATERAL (
                SELECT ROUND((
                    LEAST(100, COUNT(*) * 20) * 0.5
                  + GREATEST(0, (500 - COALESCE(MIN(ST_Distance(p.geog, c.geog)), 500)) / 5) * 0.5
                )::numeric, 2) AS score_facility
                FROM convenience_stores c
                WHERE ST_DWithin(p.geog, c.geog, 500)
            ) fac ON true
            -- 안전 점수: 파출소 50% + CCTV 50%
            LEFT JOIN LATERAL (
                WITH pol AS (
                    SELECT COUNT(*) AS cnt,
                           MIN(ST_Distance(p.geog, f.geog)) AS nearest
                    FROM facilities f
                    WHERE f.is_harmful = false
                      AND f.geog IS NOT NULL
                      AND ST_DWithin(p.geog, f.geog, 1000)
                ),
                cv AS (
                    SELECT COUNT(*) AS cnt,
                           MIN(ST_Distance(p.geog, cc.geog)) AS nearest
                    FROM cctv cc
                    WHERE ST_DWithin(p.geog, cc.geog, 1000)
                )
                SELECT ROUND((
                    (LEAST(100, pol.cnt * 25) * 0.5 + GREATEST(0, (1000 - COALESCE(pol.nearest, 1000)) / 10) * 0.5) * 0.5
                  + (LEAST(100, cv.cnt  * 2)  * 0.5 + GREATEST(0, (1000 - COALESCE(cv.nearest,  1000)) / 10) * 0.5) * 0.5
                )::numeric, 2) AS score_safety
                FROM pol, cv
            ) safety ON true
            WHERE p.geog IS NOT NULL
              AND p.deposit      BETWEEN :min_dep  AND :max_dep
              AND p.monthly_rent BETWEEN :min_rent AND :max_rent
              AND (:property_ids_empty OR p.id = ANY(:property_ids))
              AND NOT EXISTS (
                  SELECT 1 FROM facilities f
                  WHERE f.is_harmful = true
                    AND f.geog IS NOT NULL
                    AND ST_DWithin(p.geog, f.geog, :harmful_radius)
              )
            ORDER BY total_score DESC
            LIMIT :limit
        """), {
            "wt": wt, "wf": wf, "ws": ws,
            "min_dep": req.min_deposit, "max_dep": req.max_deposit,
            "min_rent": req.min_rent,   "max_rent": req.max_rent,
            "harmful_radius": req.harmful_radius,
            "limit": req.limit,
            "property_ids": req.property_ids or [],
            "property_ids_empty": len(req.property_ids) == 0,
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
                "transit":  float(r["score_transit"]  or 0),
                "facility": float(r["score_facility"] or 0),
                "safety":   float(r["score_safety"]   or 0),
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
