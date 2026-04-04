"""
properties DB → Elasticsearch 벡터 인덱싱
실행: python -m src.collectors.index_properties
"""
import sys
from pathlib import Path

# 프로젝트 루트를 sys.path에 추가 (직접 실행 호환)
_root = str(Path(__file__).resolve().parents[2])
if _root not in sys.path:
    sys.path.insert(0, _root)

from datetime import datetime

import numpy as np
from sqlalchemy import text

from src.db import engine
from src.es import es, PROPERTIES_INDEX, init_index

# ── 매물 유형 인코딩 ──────────────────────────────────────────
PROPERTY_TYPE_ENC = {
    "아파트":   1.0,
    "오피스텔": 0.67,
    "빌라":     0.33,
}

CURRENT_YEAR = datetime.now().year


def _encode_property_type(t: str | None) -> float:
    return PROPERTY_TYPE_ENC.get(t or "", 0.0)


def _minmax(val, mn, mx) -> float:
    if mx == mn:
        return 0.0
    return float(np.clip((val - mn) / (mx - mn), 0.0, 1.0))


# ── 매물 데이터 조회 ─────────────────────────────────────────
QUERY = text("""
    SELECT
        p.id,
        p.property_type,
        p.deposit,
        p.monthly_rent,
        p.exclusive_area,
        p.floor,
        p.build_year,
        p.latitude,
        p.longitude,
        -- 가장 가까운 지하철역
        nearest.station_nm   AS nearest_station,
        nearest.station_lat  AS station_lat,
        nearest.station_lng  AS station_lng,
        -- 시설 점수 (편의점, 반경 500m)
        ROUND((
            LEAST(100, fac.cnt * 20) * 0.5
          + GREATEST(0, (500 - COALESCE(fac.nearest, 500)) / 5) * 0.5
        )::numeric, 2) AS score_facility,
        -- 안전 점수 (파출소 50% + CCTV 50%)
        ROUND((
            (LEAST(100, pol.cnt * 25) * 0.5 + GREATEST(0, (1000 - COALESCE(pol.nearest, 1000)) / 10) * 0.5) * 0.5
          + (LEAST(100, cv.cnt  * 2)  * 0.5 + GREATEST(0, (1000 - COALESCE(cv.nearest,  1000)) / 10) * 0.5) * 0.5
        )::numeric, 2) AS score_safety,
        -- 반경 500m 내 유해시설 수
        COALESCE(harmful.cnt, 0) AS harmful_cnt
    FROM properties p
    LEFT JOIN LATERAL (
        SELECT station_nm,
               latitude  AS station_lat,
               longitude AS station_lng
        FROM subway_stations
        ORDER BY p.geog <-> geog
        LIMIT 1
    ) nearest ON true
    LEFT JOIN LATERAL (
        SELECT COUNT(*) AS cnt,
               MIN(ST_Distance(p.geog, c.geog)) AS nearest
        FROM convenience_stores c
        WHERE ST_DWithin(p.geog, c.geog, 500)
    ) fac ON true
    LEFT JOIN LATERAL (
        SELECT COUNT(*) AS cnt,
               MIN(ST_Distance(p.geog, f.geog)) AS nearest
        FROM facilities f
        WHERE f.is_harmful = false
          AND f.geog IS NOT NULL
          AND ST_DWithin(p.geog, f.geog, 1000)
    ) pol ON true
    LEFT JOIN LATERAL (
        SELECT COUNT(*) AS cnt,
               MIN(ST_Distance(p.geog, cc.geog)) AS nearest
        FROM cctv cc
        WHERE ST_DWithin(p.geog, cc.geog, 1000)
    ) cv ON true
    LEFT JOIN LATERAL (
        SELECT COUNT(*) AS cnt
        FROM facilities f
        WHERE f.is_harmful = true
          AND f.geog IS NOT NULL
          AND ST_DWithin(p.geog, f.geog, 500)
    ) harmful ON true
    WHERE p.geog IS NOT NULL
""")


def _build_docs():
    with engine.connect() as conn:
        rows = conn.execute(QUERY).mappings().all()

    if not rows:
        print("인덱싱할 매물이 없습니다.")
        return []

    # min-max 계산용 numpy 배열
    arr = {
        "deposit":       np.array([r["deposit"]       or 0   for r in rows], dtype=float),
        "monthly_rent":  np.array([r["monthly_rent"]  or 0   for r in rows], dtype=float),
        "exclusive_area":np.array([r["exclusive_area"]or 0   for r in rows], dtype=float),
        "floor":         np.array([r["floor"]         or 0   for r in rows], dtype=float),
        "building_age":  np.array([
            CURRENT_YEAR - r["build_year"] if r["build_year"] else 0
            for r in rows
        ], dtype=float),
        "harmful_cnt":   np.array([r["harmful_cnt"]          for r in rows], dtype=float),
    }
    mn = {k: v.min() for k, v in arr.items()}
    mx = {k: v.max() for k, v in arr.items()}

    docs = []
    for i, r in enumerate(rows):
        building_age = CURRENT_YEAR - r["build_year"] if r["build_year"] else 0

        # 유해시설 점수: 유해시설 많을수록 낮은 점수 (0=나쁨, 1=좋음)
        harmful_score = 1.0 - _minmax(r["harmful_cnt"], mn["harmful_cnt"], mx["harmful_cnt"])

        feature_vec = [
            _minmax(r["deposit"]        or 0, mn["deposit"],        mx["deposit"]),
            _minmax(r["monthly_rent"]   or 0, mn["monthly_rent"],   mx["monthly_rent"]),
            _minmax(r["exclusive_area"] or 0, mn["exclusive_area"], mx["exclusive_area"]),
            _minmax(r["floor"]          or 0, mn["floor"],          mx["floor"]),
            float(r["score_facility"]) / 100.0,
            float(r["score_safety"])   / 100.0,
            harmful_score,
            _minmax(building_age,            mn["building_age"],    mx["building_age"]),
            _encode_property_type(r["property_type"]),
        ]

        doc = {
            "_index": PROPERTIES_INDEX,
            "_id":    str(r["id"]),
            "_source": {
                "property_id":     r["id"],
                "property_type":   r["property_type"],
                "deposit":         r["deposit"],
                "monthly_rent":    r["monthly_rent"],
                "exclusive_area":  r["exclusive_area"],
                "floor":           r["floor"],
                "score_facility":  r["score_facility"],
                "score_safety":    r["score_safety"],
                "score_harmful":   round(harmful_score, 4),
                "building_age":    building_age,
                "latitude":        r["latitude"],
                "longitude":       r["longitude"],
                "nearest_station": r["nearest_station"],
                "station_location": (
                    {"lat": r["station_lat"], "lon": r["station_lng"]}
                    if r["station_lat"] and r["station_lng"] else None
                ),
                "feature_vec": [round(v, 6) for v in feature_vec],
            },
        }
        docs.append(doc)

    return docs


def run():
    init_index()

    print("매물 데이터 조회 중...")
    docs = _build_docs()
    if not docs:
        return

    print(f"총 {len(docs)}건 인덱싱 시작...")

    from elasticsearch.helpers import bulk
    success, errors = bulk(es, docs, raise_on_error=False)
    print(f"완료: {success}건 성공, {len(errors)}건 실패")
    if errors:
        for e in errors[:5]:
            print(" 오류:", e)


if __name__ == "__main__":
    run()
