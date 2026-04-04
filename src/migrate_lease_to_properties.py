"""
lease_transactions → properties 이전 스크립트

매물별(address + floor + exclusive_area + property_type) 가장 최근 거래 1건을
properties 테이블에 호가로 삽입하고, lease_transactions는 전체 삭제.

실행: python -m src.migrate_lease_to_properties
"""
import re
import sys
from pathlib import Path

_root = str(Path(__file__).resolve().parents[1])
if _root not in sys.path:
    sys.path.insert(0, _root)

from sqlalchemy import text
from src.db import engine


def _parse_region(address):
    m = re.search(r'(\S+구)\b', address or '')
    return m.group(1) if m else None


def run(dry_run: bool = False):
    with engine.connect() as conn:
        # ── 1. 매물별 최신 거래 1건 조회 (id도 포함) ─────────────────
        rows = conn.execute(text("""
            SELECT DISTINCT ON (address, floor, exclusive_area, property_type)
                id, property_type, exclusive_area, floor, build_year,
                deposit, monthly_rent, address, latitude, longitude
            FROM lease_transactions
            WHERE (deposit > 0 OR monthly_rent > 0)
              AND address IS NOT NULL
            ORDER BY
                address, floor, exclusive_area, property_type,
                deal_year  DESC,
                deal_month DESC,
                deal_day   DESC
        """)).mappings().all()

        print(f"이전 대상 매물 수: {len(rows)}건")

        if dry_run:
            print("[dry-run] 실제 변경 없이 종료합니다.")
            return

        # ── 2. properties에 삽입 ──────────────────────────────────────
        inserted = 0
        inserted_ids = []
        for r in rows:
            trade_type = '월세' if (r['monthly_rent'] or 0) > 0 else '전세'
            region = _parse_region(r['address'])
            lat = r['latitude']
            lng = r['longitude']

            conn.execute(text("""
                INSERT INTO properties
                    (property_type, exclusive_area, floor, build_year,
                     deposit, monthly_rent, trade_type,
                     address, region, latitude, longitude, geog)
                VALUES (
                    :property_type, :exclusive_area, :floor, :build_year,
                    :deposit, :monthly_rent, :trade_type,
                    :address, :region, :lat, :lng,
                    CASE WHEN :lat2 IS NOT NULL AND :lng2 IS NOT NULL
                         THEN ST_SetSRID(ST_MakePoint(:lng2, :lat2), 4326)::geography
                         ELSE NULL
                    END
                )
            """), {
                'property_type':  r['property_type'],
                'exclusive_area': r['exclusive_area'],
                'floor':          r['floor'],
                'build_year':     r['build_year'],
                'deposit':        int(r['deposit'] or 0),
                'monthly_rent':   int(r['monthly_rent'] or 0),
                'trade_type':     trade_type,
                'address':        r['address'],
                'region':         region,
                'lat':            lat,
                'lng':            lng,
                'lat2':           lat,
                'lng2':           lng,
            })
            inserted_ids.append(r['id'])
            inserted += 1

        print(f"properties 삽입 완료: {inserted}건")

        # ── 3. 최신 거래(properties로 이전한 것)만 lease_transactions에서 삭제 ──
        deleted = conn.execute(
            text("DELETE FROM lease_transactions WHERE id = ANY(:ids)"),
            {'ids': inserted_ids}
        ).rowcount
        print(f"lease_transactions 삭제 완료: {deleted}건 (나머지 이전 거래는 유지)")

        conn.commit()
        print("커밋 완료.")


if __name__ == '__main__':
    dry = '--dry-run' in sys.argv
    run(dry_run=dry)
