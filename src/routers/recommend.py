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


# ── API 엔드포인트 ────────────────────────────────────────────
@router.post("/recommend", response_model=RecommendResponse)
def recommend(req: RecommendRequest):
    # 1) 가중치 정규화
    w_sum = req.w_transit + req.w_facility + req.w_safety or 1
    wt = req.w_transit  / w_sum
    wf = req.w_facility / w_sum
    ws = req.w_safety   / w_sum

    with engine.connect() as conn:
        # 2) 사전 계산된 점수 조회 + 유해시설 제외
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
