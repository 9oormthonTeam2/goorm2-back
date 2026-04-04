"""
유해시설 CSV → facilities DB 적재
실행: python -m src.collectors.load_bus_stops [csv_path]
"""
import sys
from pathlib import Path

# 프로젝트 루트를 sys.path에 추가 (직접 실행 호환)
_root = str(Path(__file__).resolve().parents[2])
if _root not in sys.path:
    sys.path.insert(0, _root)

import pandas as pd
from sqlalchemy import text
from src.db import engine

CSV_PATH = sys.argv[1] if len(sys.argv) > 1 else (
    '/Users/parkhyunsik/Downloads/'
    '식품_단란주점영업_서울특별시경기도-simple.csv'
)

if __name__ == '__main__':
    print(f"읽는 중: {CSV_PATH}")
    df = pd.read_csv(CSV_PATH, encoding='cp949')
    print(f"원본 행 수: {len(df)}")

    # 컬럼명 → DB 컬럼명으로 변환
    df = df.rename(columns={
        '사업장명':        'facility_nm',
        '업태구분명':       'facility_type',
        '도로명주소':       'address'
    })

    # 유해시설 여부 True로 설정
    df['is_harmful'] = True

    # bus_stops 테이블 컬럼만 유지
    keep_cols = [c for c in ['id', 'facility_nm', 'facility_type','address', 'latitude','longitude','is_harmful','lawd_cd'] if c in df.columns]
    df = df[keep_cols]

    print(f"적재 대상: {len(df)}행")

    # 시퀀스를 현재 max id 이후로 리셋 (기존 데이터와 충돌 방지)
    with engine.connect() as conn:
        conn.execute(text(
            "SELECT setval('facilities_id_seq', COALESCE((SELECT MAX(id) FROM facilities), 0))"
        ))
        conn.commit()

    df.to_sql('facilities', engine, if_exists='append', index=False, chunksize=1000)
    print(f"완료! {len(df)}건 적재됨")
