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
        # ── 1. dry-run: 이전 대상 건수만 출력 ───────────────────────
        if dry_run:
            count = conn.execute(text("""
                SELECT COUNT(*) FROM (
                    SELECT DISTINCT ON (address, floor, exclusive_area, property_type) id
                    FROM lease_transactions
                    WHERE (deposit > 0 OR monthly_rent > 0)
                      AND address IS NOT NULL
                    ORDER BY address, floor, exclusive_area, property_type,
                             deal_year DESC, deal_month DESC, deal_day DESC
                ) sub
            """)).scalar()
            print(f"이전 대상 매물 수: {count:,}건")
            print("[dry-run] 실제 변경 없이 종료합니다.")
            return

        # ── 2. 매물별 최신 거래 → properties 단일 INSERT ─────────────
        result = conn.execute(text("""
            WITH latest AS (
                SELECT DISTINCT ON (address, floor, exclusive_area, property_type)
                    id, property_type, exclusive_area, floor, build_year,
                    deposit, monthly_rent, address, latitude, longitude
                FROM lease_transactions
                WHERE (deposit > 0 OR monthly_rent > 0)
                  AND address IS NOT NULL
                ORDER BY
                    address, floor, exclusive_area, property_type,
                    deal_year DESC, deal_month DESC, deal_day DESC
            )
            INSERT INTO properties
                (property_type, exclusive_area, floor, build_year,
                 deposit, monthly_rent, trade_type,
                 address, region, latitude, longitude, geog)
            SELECT
                property_type,
                exclusive_area,
                floor,
                build_year,
                deposit::int,
                monthly_rent::int,
                CASE WHEN monthly_rent > 0 THEN '월세' ELSE '전세' END,
                address,
                (regexp_match(address, '(\\S+구)\\b'))[1],
                latitude,
                longitude,
                CASE WHEN latitude IS NOT NULL AND longitude IS NOT NULL
                     THEN ST_SetSRID(ST_MakePoint(longitude, latitude), 4326)::geography
                     ELSE NULL
                END
            FROM latest
        """))
        inserted = result.rowcount
        print(f"properties 삽입 완료: {inserted:,}건")

        # ── 3. 최신 거래만 lease_transactions에서 삭제 ───────────────
        deleted = conn.execute(text("""
            DELETE FROM lease_transactions
            WHERE id IN (
                SELECT DISTINCT ON (address, floor, exclusive_area, property_type) id
                FROM lease_transactions
                WHERE (deposit > 0 OR monthly_rent > 0)
                  AND address IS NOT NULL
                ORDER BY address, floor, exclusive_area, property_type,
                         deal_year DESC, deal_month DESC, deal_day DESC
            )
        """)).rowcount
        print(f"lease_transactions 삭제 완료: {deleted:,}건 (나머지 이전 거래는 유지)")

        conn.commit()
        print("커밋 완료.")


if __name__ == '__main__':
    dry = '--dry-run' in sys.argv
    run(dry_run=dry)
