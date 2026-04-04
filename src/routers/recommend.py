from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import text
from src.db import engine
from src.models.responses import RecommendResponse

router = APIRouter(prefix="/api", tags=["recommend"])


# ── Request 모델 ──────────────────────────────────────────────
class RecommendRequest(BaseModel):
    gu:           list[str]  = Field(default=[], description="지역 이름 필터 (예: ['강남'])")
    trade_type:   list[str]  = Field(default=[], description="거래유형 필터 (예: ['월세'])")
    min_deposit:  int        = Field(0,     description="최소 보증금 (만원)")
    max_deposit:  int        = Field(99999, description="최대 보증금 (만원)")
    min_rent:     int        = Field(0,     description="최소 월세 (만원)")
    max_rent:     int        = Field(500,   description="최대 월세 (만원)")
    w_transit:    float      = Field(5, ge=0, le=10, description="교통 가중치")
    w_facility:   float      = Field(5, ge=0, le=10, description="시설 가중치")
    w_safety:     float      = Field(5, ge=0, le=10, description="안전 가중치")
    harmful_radius: int      = Field(300, ge=0, le=2000, description="유해시설 제외 반경(m)")
    limit:        int        = Field(3, ge=1, le=100)
    property_ids: list[int]  = Field(default=[], description="점수를 매길 매물 ID 목록 (비어 있으면 전체 검색)")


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
            WITH
            -- 0) 조건에 맞는 매물만 먼저 추림 (이후 JOIN 대상 축소)
            fp AS (
                SELECT id, geog, title, address, deposit, monthly_rent,
                       trade_type, exclusive_area, floor, build_year,
                       latitude, longitude
                FROM properties
                WHERE geog IS NOT NULL
                  AND deposit      BETWEEN :min_dep  AND :max_dep
                  AND monthly_rent BETWEEN :min_rent AND :max_rent
                  AND (:gu_empty    OR address    ILIKE ANY(:gu_patterns))
                  AND (:trade_empty OR trade_type  = ANY(:trade_type))
                  AND (:property_ids_empty OR id = ANY(:property_ids))
                  AND NOT EXISTS (
                      SELECT 1 FROM facilities f
                      WHERE f.is_harmful = true
                        AND f.geog IS NOT NULL
                        AND ST_DWithin(properties.geog, f.geog, :harmful_radius)
                  )
            ),
            -- 1) 지하철: 반경 1km 내 COUNT + 최근접 거리 (인덱스 한 번만 탐색)
            sub_agg AS (
                SELECT fp.id,
                       COUNT(*)                           AS cnt,
                       MIN(ST_Distance(fp.geog, s.geog)) AS nearest
                FROM fp
                LEFT JOIN subway_stations s ON ST_DWithin(fp.geog, s.geog, 1000)
                GROUP BY fp.id
            ),
            -- 2) 버스정류장: 반경 500m
            bus_agg AS (
                SELECT fp.id,
                       COUNT(*)                           AS cnt,
                       MIN(ST_Distance(fp.geog, b.geog)) AS nearest
                FROM fp
                LEFT JOIN bus_stops b ON ST_DWithin(fp.geog, b.geog, 500)
                GROUP BY fp.id
            ),
            -- 3) 편의점: 반경 300m
            conv_agg AS (
                SELECT fp.id,
                       COUNT(*)                           AS cnt,
                       MIN(ST_Distance(fp.geog, c.geog)) AS nearest
                FROM fp
                LEFT JOIN convenience_stores c ON ST_DWithin(fp.geog, c.geog, 300)
                GROUP BY fp.id
            ),
            -- 4) 파출소(안전시설): 반경 1km
            pol_agg AS (
                SELECT fp.id,
                       COUNT(*)                           AS cnt,
                       MIN(ST_Distance(fp.geog, f.geog)) AS nearest
                FROM fp
                LEFT JOIN facilities f ON ST_DWithin(fp.geog, f.geog, 1000)
                                       AND f.is_harmful = false
                                       AND f.geog IS NOT NULL
                GROUP BY fp.id
            ),
            -- 5) CCTV: 반경 1km
            cctv_agg AS (
                SELECT fp.id,
                       COUNT(*)                            AS cnt,
                       MIN(ST_Distance(fp.geog, cc.geog)) AS nearest
                FROM fp
                LEFT JOIN cctv cc ON ST_DWithin(fp.geog, cc.geog, 1000)
                GROUP BY fp.id
            ),
        scored AS (
            SELECT
                fp.id, fp.title, fp.address, fp.deposit, fp.monthly_rent,
                fp.trade_type, fp.exclusive_area, fp.floor, fp.build_year,
                fp.latitude, fp.longitude,
                -- 교통 점수 (지하철 60% + 버스 40%)
                ROUND((
                    (LEAST(100, COALESCE(sa.cnt,0) * 20) * 0.5
                   + GREATEST(0, (1000 - COALESCE(sa.nearest, 1000)) / 10) * 0.5) * 0.6
                  + (LEAST(100, COALESCE(ba.cnt,0) * 5)  * 0.5
                   + GREATEST(0, (1000 - COALESCE(ba.nearest, 1000))  / 10) * 0.5) * 0.4
                )::numeric, 2) AS score_transit,
                sa.nearest AS nearest_subway_m,
                ba.nearest AS nearest_bus_m,
                -- 시설 점수 (편의점)
                ROUND((
                    LEAST(100, COALESCE(ca.cnt,0) * 20) * 0.5
                  + GREATEST(0, (500 - COALESCE(ca.nearest, 500)) / 5) * 0.5
                )::numeric, 2) AS score_facility,
                -- 안전 점수 (파출소 50% + CCTV 50%)
                ROUND((
                    (LEAST(100, COALESCE(pa.cnt,0) * 25) * 0.5
                   + GREATEST(0, (1000 - COALESCE(pa.nearest, 1000)) / 10) * 0.5) * 0.5
                  + (LEAST(100, COALESCE(cv.cnt,0) * 2)  * 0.5
                   + GREATEST(0, (1000 - COALESCE(cv.nearest, 1000))  / 10) * 0.5) * 0.5
                )::numeric, 2) AS score_safety,
                -- 최종 점수
                ROUND((
                    :wt * (
                        (LEAST(100, COALESCE(sa.cnt,0) * 20) * 0.5
                       + GREATEST(0, (1000 - COALESCE(sa.nearest, 1000)) / 10) * 0.5) * 0.6
                      + (LEAST(100, COALESCE(ba.cnt,0) * 5)  * 0.5
                       + GREATEST(0, (1000 - COALESCE(ba.nearest, 1000))  / 10) * 0.5) * 0.4
                    )
                  + :wf * (
                        LEAST(100, COALESCE(ca.cnt,0) * 20) * 0.5
                      + GREATEST(0, (500 - COALESCE(ca.nearest, 500)) / 5) * 0.5
                    )
                  + :ws * (
                        (LEAST(100, COALESCE(pa.cnt,0) * 25) * 0.5
                       + GREATEST(0, (1000 - COALESCE(pa.nearest, 1000)) / 10) * 0.5) * 0.5
                      + (LEAST(100, COALESCE(cv.cnt,0) * 2)  * 0.5
                       + GREATEST(0, (1000 - COALESCE(cv.nearest, 1000))  / 10) * 0.5) * 0.5
                    )
                )::numeric, 2) AS total_score
            FROM fp
            LEFT JOIN sub_agg  sa ON fp.id = sa.id
            LEFT JOIN bus_agg  ba ON fp.id = ba.id
            LEFT JOIN conv_agg ca ON fp.id = ca.id
            LEFT JOIN pol_agg  pa ON fp.id = pa.id
            LEFT JOIN cctv_agg cv ON fp.id = cv.id
        ),
        -- 6) 같은 주소(건물)에서 최고점 1개만 남기기
        deduped AS (
            SELECT DISTINCT ON (address) *
            FROM scored
            ORDER BY address, total_score DESC
        )
        SELECT * FROM deduped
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
            "gu_patterns": [f"%{g}%" for g in req.gu] if req.gu else [],
            "gu_empty": len(req.gu) == 0,
            "trade_type": req.trade_type or [],
            "trade_empty": len(req.trade_type) == 0,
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
