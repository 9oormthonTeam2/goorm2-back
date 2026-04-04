from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text

from src.db import engine
from src.models.responses import PropertiesResponse, PropertyDetail

router = APIRouter(prefix="/api", tags=["properties"])


# ══════════════════════════════════════════════════════════
# GET /api/properties  — 매물 목록 (검색 + 필터)
# ══════════════════════════════════════════════════════════
@router.get('/properties', response_model=PropertiesResponse)
def get_properties(
    q:               Optional[str]       = Query(None, description="단지명·주소 검색"),
    gu:              Optional[list[str]] = Query(None, description="강남, 서초, 송파"),
    property_type:   Optional[list[str]] = Query(None, description="아파트, 오피스텔, 연립다세대, 단독다가구"),
    trade_type:      Optional[list[str]] = Query(None, description="월세, 전세"),
    min_deposit:     Optional[int]       = Query(None, ge=0, description="최소 보증금 (만원)"),
    max_deposit:     Optional[int]       = Query(None, ge=0, description="최대 보증금 (만원)"),
    min_rent:        Optional[int]       = Query(None, ge=0, description="최소 월세 (만원)"),
    max_rent:        Optional[int]       = Query(None, ge=0, description="최대 월세 (만원)"),
    exclude_harmful: bool                = Query(False, description="유해시설 OFF — 반경 내 유해시설 5개 이상 매물 제외"),
    harmful_radius:  int                 = Query(300, ge=0, le=2000, description="유해시설 제외 반경 (미터)"),
    page:            int                 = Query(1, ge=1),
    limit:           int                 = Query(100, ge=1),
):
    conditions: list[str] = ["latitude IS NOT NULL"]
    params: dict = {}

    # 검색어
    if q:
        conditions.append("(title ILIKE :q OR address ILIKE :q)")
        params['q'] = f'%{q}%'

    # 구 필터 — 파라미터화로 SQL 인젝션 방지
    if gu:
        gu_clauses = []
        for i, g in enumerate(gu):
            key = f'gu_{i}'
            gu_clauses.append(f"address ILIKE :{key}")
            params[key] = f'%{g}%'
        conditions.append(f"({' OR '.join(gu_clauses)})")

    # 매물 유형 필터
    if property_type:
        conditions.append("property_type = ANY(:property_type)")
        params['property_type'] = property_type

    # 거래유형 필터
    if trade_type:
        conditions.append("trade_type = ANY(:trade_type)")
        params['trade_type'] = trade_type

    # 보증금 범위
    if min_deposit is not None:
        conditions.append("deposit >= :min_deposit")
        params['min_deposit'] = min_deposit
    if max_deposit is not None:
        conditions.append("deposit <= :max_deposit")
        params['max_deposit'] = max_deposit

    # 월세 범위
    if min_rent is not None:
        conditions.append("monthly_rent >= :min_rent")
        params['min_rent'] = min_rent
    if max_rent is not None:
        conditions.append("monthly_rent <= :max_rent")
        params['max_rent'] = max_rent

    # 유해시설 OFF — 반경 내 유해시설 5개 이상 매물 제외
    if exclude_harmful:
        conditions.append("""
            geog IS NOT NULL
            AND (
                SELECT COUNT(*) FROM facilities f
                WHERE f.is_harmful = true
                  AND f.geog IS NOT NULL
                  AND ST_DWithin(properties.geog, f.geog, :harmful_radius)
            ) < 5
        """)
        params['harmful_radius'] = harmful_radius

    where = " AND ".join(conditions)

    # count_params: limit/offset 추가 전에 복사해야 total이 limit에 영향받지 않음
    count_params = dict(params)
    params['limit']  = limit
    params['offset'] = (page - 1) * limit

    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT
                id, property_type, title, address,
                exclusive_area, floor, build_year,
                deposit, monthly_rent, trade_type,
                latitude, longitude, region, url
            FROM properties
            WHERE {where}
            ORDER BY id
            LIMIT :limit OFFSET :offset
        """), params).mappings().all()

        total = conn.execute(
            text(f"SELECT COUNT(*) FROM properties WHERE {where}"),
            count_params,
        ).scalar() or 0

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
        row = conn.execute(text("""
            SELECT
                id, source_id, danji_id, property_type, title, address,
                exclusive_area, floor, build_year, deposit, monthly_rent,
                trade_type, latitude, longitude, region, url,
                created_at, updated_at
            FROM properties
            WHERE id = :id
        """), {'id': property_id}).mappings().first()

        if not row:
            raise HTTPException(status_code=404, detail='매물을 찾을 수 없습니다.')

        prop = dict(row)

        # 해당 건물의 거래 요약 (최근 12개월)
        summary = conn.execute(text("""
            SELECT
                COUNT(*)                             AS total_count,
                ROUND(AVG(monthly_rent)::numeric, 0) AS avg_monthly_rent,
                ROUND(AVG(deposit)::numeric, 0)      AS avg_deposit,
                MAX(deal_year * 100 + deal_month)    AS latest_deal_ym
            FROM lease_transactions
            WHERE address = :addr
              AND (deal_year * 100 + deal_month) >= (
                  EXTRACT(YEAR FROM NOW())::int * 100 +
                  EXTRACT(MONTH FROM NOW())::int - 12
              )
        """), {'addr': prop['address']}).mappings().first()

        # 최근 3개 실거래 내역 (중복 제거)
        tx_rows = conn.execute(text("""
            SELECT DISTINCT ON (deal_year, deal_month, deposit, monthly_rent)
                deal_year, deal_month,
                ROUND(deposit::numeric, 0)      AS deposit,
                ROUND(monthly_rent::numeric, 0) AS monthly_rent
            FROM lease_transactions
            WHERE address = :addr
            ORDER BY deal_year DESC, deal_month DESC, deposit DESC, monthly_rent DESC
            LIMIT 3
        """), {'addr': prop['address']}).mappings().all()

        # 전월세 전환율: (월세 × 12) / (전세 평균보증금 - 월세 평균보증금) × 100
        rate_row = conn.execute(text("""
            SELECT
                AVG(CASE WHEN monthly_rent = 0 THEN deposit END) AS avg_jeonse,
                AVG(CASE WHEN monthly_rent > 0 THEN monthly_rent END) AS avg_rent,
                AVG(CASE WHEN monthly_rent > 0 THEN deposit END) AS avg_wolse_deposit
            FROM lease_transactions
            WHERE address = :addr
        """), {'addr': prop['address']}).mappings().first()

    prop['recent_summary'] = dict(summary) if summary and summary['total_count'] else None

    # 최근 실거래 3건 포맷팅
    recent_transactions = []
    for tx in tx_rows:
        trade = "전세" if (tx['monthly_rent'] or 0) == 0 else "월세"
        recent_transactions.append({
            'year_month': f"{tx['deal_year']}년 {tx['deal_month']}월",
            'deposit': int(tx['deposit']) if tx['deposit'] is not None else None,
            'monthly_rent': int(tx['monthly_rent']) if tx['monthly_rent'] is not None else None,
            'trade_type': trade,
        })
    prop['recent_transactions'] = recent_transactions

    # 전월세 전환율 계산
    prop['jeonse_conversion_rate'] = None
    if rate_row:
        avg_jeonse = rate_row['avg_jeonse']
        avg_rent = rate_row['avg_rent']
        avg_wolse_dep = rate_row['avg_wolse_deposit'] or 0
        if avg_jeonse and avg_rent and (avg_jeonse - avg_wolse_dep) > 0:
            rate = (avg_rent * 12) / (avg_jeonse - avg_wolse_dep) * 100
            prop['jeonse_conversion_rate'] = round(rate, 2)

    return prop
