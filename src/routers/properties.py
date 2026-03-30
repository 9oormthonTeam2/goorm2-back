from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text
from typing import Optional
from src.db import engine
from src.models.responses import PropertiesResponse, PropertyDetail

router = APIRouter(prefix="/api", tags=["properties"])


# ══════════════════════════════════════════════════════════
# GET /api/properties  — 매물 목록 (검색 + 필터)
# ══════════════════════════════════════════════════════════
@router.get('/properties', response_model=PropertiesResponse)
def get_properties(
    q:       Optional[str]       = Query(None, description="단지명·주소 검색"),
    region:  Optional[list[str]] = Query(None, description="서울, 경기, 인천"),
    type:    Optional[list[str]] = Query(None, description="아파트, 오피스텔, 연립다세대, 단독다가구"),
    notable: Optional[str]       = Query(None, description="전세가율90 | 회전율200"),
    page:    int                  = Query(1, ge=1),
    limit:   int                  = Query(20, ge=1, le=100),
):
    conditions = ["latitude IS NOT NULL"]
    params: dict = {}

    # 검색어
    if q:
        conditions.append("(title ILIKE :q OR address ILIKE :q)")
        params['q'] = f'%{q}%'

    # 지역 필터
    if region:
        conditions.append("region = ANY(:region)")
        params['region'] = region

    # 유형 필터
    if type:
        conditions.append("property_type = ANY(:ptype)")
        params['ptype'] = type

    # 주목 매물 필터 (Step 2 데이터 준비 후 활성화)
    if notable == '전세가율90':
        conditions.append("jeonse_ratio >= 90")
    elif notable == '회전율200':
        conditions.append("turnover_rate >= 200")

    where = " AND ".join(conditions)
    offset = (page - 1) * limit
    params['limit'] = limit
    params['offset'] = offset

    sql_data = text(f"""
        SELECT
            id, property_type, title, address,
            exclusive_area, floor, build_year,
            deposit, monthly_rent, trade_type,
            latitude, longitude, region,
            jeonse_ratio, turnover_rate, url
        FROM properties
        WHERE {where}
        ORDER BY id
        LIMIT :limit OFFSET :offset
    """)

    sql_count = text(f"SELECT COUNT(*) FROM properties WHERE {where}")

    with engine.connect() as conn:
        rows  = conn.execute(sql_data,  params).mappings().all()
        total = conn.execute(sql_count, {k: v for k, v in params.items()
                                         if k not in ('limit', 'offset')}).scalar()

    return {
        'items': [dict(r) for r in rows],
        'total': total,
        'page':  page,
        'limit': limit,
    }


# ══════════════════════════════════════════════════════════
# GET /api/properties/{id}  — 매물 상세
# ══════════════════════════════════════════════════════════
@router.get('/properties/{property_id}', response_model=PropertyDetail)
def get_property(property_id: int):
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT * FROM properties WHERE id = :id"),
            {'id': property_id}
        ).mappings().first()

    if not row:
        raise HTTPException(status_code=404, detail='매물을 찾을 수 없습니다.')

    prop = dict(row)

    # 해당 건물의 거래 요약 (최근 12개월)
    with engine.connect() as conn:
        summary = conn.execute(text("""
            SELECT
                COUNT(*)                                    AS total_count,
                ROUND(AVG(monthly_rent)::numeric, 0)        AS avg_monthly_rent,
                ROUND(AVG(deposit)::numeric, 0)             AS avg_deposit,
                MAX(deal_year * 100 + deal_month)           AS latest_deal_ym
            FROM lease_transactions
            WHERE address = :addr
              AND (deal_year * 100 + deal_month) >= (
                  EXTRACT(YEAR FROM NOW())::int * 100 +
                  EXTRACT(MONTH FROM NOW())::int - 12
              )
        """), {'addr': prop['address']}).mappings().first()

    prop['recent_summary'] = dict(summary) if summary else {}

    return prop
