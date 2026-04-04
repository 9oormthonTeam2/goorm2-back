"""
직방 크롤러 + DB 저장
  - fetch_items(danji_id, property_type)  : 매물 목록 반환
  - save_to_db(items, property_type, danji_id) : properties 테이블에 upsert
  - __main__ : python -m src.zig_crawl 로 실행
"""
import re
import sys
from pathlib import Path

import requests

_root = str(Path(__file__).resolve().parents[1])
if _root not in sys.path:
    sys.path.insert(0, _root)

HEADERS = {
    "User-Agent":   "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36",
    "Origin":       "https://www.zigbang.com",
    "Referer":      "https://www.zigbang.com/",
    "Accept":       "application/json, text/plain, */*",
    "Content-Type": "application/json"
}

# 매물 유형별 API 경로 / 웹 URL 경로
PROPERTY_CONFIG = {
    '오피스텔':  {'api_path': 'officetels', 'url_path': 'officetel'},
    '아파트':    {'api_path': 'apt',        'url_path': 'apt'},
    '연립다세대': {'api_path': 'villa',     'url_path': 'villa'},
}


# ── 내부 유틸 ─────────────────────────────────────────────────

def _parse_build_year(item: dict) -> int | None:
    """사용승인일(또는 유사 필드)에서 연도 추출"""
    for key in ('사용승인일', 'approval_date', 'approvalDate', 'build_year', 'buildYear'):
        val = item.get(key)
        if val:
            try:
                return int(str(val)[:4])
            except (ValueError, TypeError):
                continue
    return None


def _parse_region(address: str) -> str | None:
    """주소에서 구 추출: '서울특별시 강남구 ...' → '강남구'"""
    m = re.search(r'(\S+구)\b', address or '')
    return m.group(1) if m else None


def _parse_floor(item: dict) -> int:
    floor_raw = str(item.get('floor') or '0')
    floor_map = {'저': 2, '중': 7, '고': 14}
    return floor_map.get(floor_raw, int(floor_raw) if floor_raw.isdigit() else 5)


def _parse_area(item: dict) -> float:
    exclusive = item.get('전용면적') or {}
    if isinstance(exclusive, dict):
        return float(exclusive.get('m2', 0))
    return float(item.get('size_m2') or 0)


# ── 크롤링 ────────────────────────────────────────────────────

def fetch_items(danji_id: int, property_type: str = '오피스텔') -> list[dict] | None:
    """직방 단지 ID + 매물 유형으로 현재 매물 목록 반환"""
    cfg = PROPERTY_CONFIG.get(property_type, PROPERTY_CONFIG['오피스텔'])
    api_path = cfg['api_path']
    url_path = cfg['url_path']

    list_url = (
        f"https://apis.zigbang.com/house/property/v1/items/{api_path}/{danji_id}"
        "?salesPriceMin=0&depositMin=0&rentMin=0"
    )
    list_res = requests.get(list_url, headers=HEADERS, timeout=10)
    print(f"[DEBUG] list URL: {list_url}")
    print(f"[DEBUG] status: {list_res.status_code}")
    if list_res.status_code != 200:
        print(f"[DEBUG] 응답 내용: {list_res.text[:500]}")
        return None

    raw = list_res.json()
    print(f"[DEBUG] 응답 최상위 키: {list(raw.keys())}")
    items_data = raw.get('items', [])
    if items_data:
        print(f"[DEBUG] items[0] 샘플: {items_data[0]}")
    item_ids = [i.get('id') for i in items_data if i.get('id')]
    print(f"매물 ID 수 (단지 {danji_id} / {property_type}): {len(item_ids)}")
    if not item_ids:
        return []

    detail_res = requests.post(
        "https://apis.zigbang.com/house/property/v1/items/list",
        headers=HEADERS,
        json={"itemIds": item_ids[:100]},
        timeout=10
    )
    print(f"[DEBUG] detail status: {detail_res.status_code}")
    raw_detail = detail_res.json()
    print(f"[DEBUG] detail 최상위 키: {list(raw_detail.keys())}")
    items = raw_detail.get('items', [])
    if items:
        print(f"[DEBUG] items[0] 키: {list(items[0].keys())}")
    print(f"상세 매물 수: {len(items)}")

    result = []
    for item in items:
        deposit      = int(item.get('deposit') or 0)
        monthly_rent = int(item.get('rent') or 0)

        # 전세는 rent=0, deposit>0
        if deposit == 0 and monthly_rent == 0:
            continue

        trade_type = '월세' if monthly_rent > 0 else '전세'
        address    = item.get('addressOrigin', {}).get('fullText', '')

        result.append({
            'item_id':        item.get('item_id'),
            'title':          item.get('title', ''),
            'address':        address,
            'region':         _parse_region(address),
            'exclusive_area': _parse_area(item),
            'floor':          _parse_floor(item),
            'build_year':     _parse_build_year(item),
            'deposit':        deposit,
            'monthly_rent':   monthly_rent,
            'trade_type':     trade_type,
            'lat':            item.get('location', {}).get('lat'),
            'lng':            item.get('location', {}).get('lng'),
            'url': f"https://www.zigbang.com/home/{url_path}/items/{item.get('item_id')}",
        })

    return result


# ── DB 저장 ───────────────────────────────────────────────────

def save_to_db(items: list[dict], property_type: str, danji_id: int) -> int:
    """properties 테이블에 삽입. source_id 중복이면 건너뜀. 삽입 건수 반환."""
    from sqlalchemy import text
    from src.db import engine

    inserted = 0
    with engine.connect() as conn:
        for item in items:
            if not item.get('lat') or not item.get('lng'):
                continue

            source_id = str(item['item_id']) if item.get('item_id') else None

            conn.execute(text("""
                INSERT INTO properties
                    (source_id, danji_id, property_type, title, address, region,
                     exclusive_area, floor, build_year,
                     deposit, monthly_rent, trade_type,
                     latitude, longitude, geog, url)
                SELECT
                    :source_id, :danji_id, :property_type, :title, :address, :region,
                    :exclusive_area, :floor, :build_year,
                    :deposit, :monthly_rent, :trade_type,
                    :lat, :lng,
                    ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography,
                    :url
                WHERE NOT EXISTS (
                    SELECT 1 FROM properties WHERE source_id = :source_id
                )
            """), {
                'source_id':     source_id,
                'danji_id':      danji_id,
                'property_type': property_type,
                'title':         item.get('title', ''),
                'address':       item.get('address', ''),
                'region':        item.get('region'),
                'exclusive_area':item.get('exclusive_area'),
                'floor':         item.get('floor'),
                'build_year':    item.get('build_year'),
                'deposit':       item.get('deposit', 0),
                'monthly_rent':  item.get('monthly_rent', 0),
                'trade_type':    item.get('trade_type'),
                'lat':           item['lat'],
                'lng':           item['lng'],
                'url':           item.get('url', ''),
            })
            inserted += 1

        conn.commit()

    return inserted


# ── 스크립트 실행 ──────────────────────────────────────────────
# 사용법: python -m src.zig_crawl 아파트 12345 67890 ...
#         python -m src.zig_crawl 연립다세대 11111
if __name__ == '__main__':
    if len(sys.argv) < 3:
        print("사용법: python -m src.zig_crawl <매물유형> <단지ID> [단지ID ...]")
        print("  매물유형: 아파트 | 연립다세대 | 오피스텔")
        sys.exit(1)

    ptype    = sys.argv[1]
    danji_ids = [int(x) for x in sys.argv[2:]]

    if ptype not in PROPERTY_CONFIG:
        print(f"지원하지 않는 매물 유형: {ptype}")
        sys.exit(1)

    total_inserted = 0
    for did in danji_ids:
        print(f"\n[{ptype}] 단지 {did} 크롤링 중...")
        items = fetch_items(did, ptype)
        if not items:
            print(f"  → 매물 없음")
            continue
        n = save_to_db(items, ptype, did)
        print(f"  → {n}건 삽입 완료")
        total_inserted += n

    print(f"\n전체 {total_inserted}건 삽입 완료")
