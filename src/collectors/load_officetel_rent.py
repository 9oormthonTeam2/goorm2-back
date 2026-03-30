"""
오피스텔 전월세 실거래가 CSV → lease_transactions DB 적재
실행: python -m src.collectors.load_officetel_rent <csv_path>
"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pandas as pd
from src.db import engine

CSV_PATH = sys.argv[1] if len(sys.argv) > 1 else (
    '/Users/parkhyunsik/Downloads/'
    '국토교통부_서울경기버스정류장위치정보_20251031.csv'
)

if __name__ == '__main__':
    print(f"읽는 중: {CSV_PATH}")
    df = pd.read_csv(CSV_PATH, encoding='euc-kr')
    print(f"원본 행 수: {len(df)}")

    # lawdCd, roadnm 제외 (없는 컬럼은 무시)
    #drop_cols = [c for c in ['lawdCd', 'roadnm','umdNm','jibun','mhouseNm',''] if c in df.columns]
    #df = df.drop(columns=drop_cols)

    # 컬럼명 → DB 컬럼명으로 변환
    df = df.rename(columns={
        '정류장번호':        'id',
        '정류장명':       'stop_nm',
        '위도':       'latitude',
        '경도':         'longtitude'
    })

    # facilities 테이블 컬럼만 유지
    keep_cols = [c for c in ['id', 'stop_nm', 'latitude','longtitude'] if c in df.columns]
    df = df[keep_cols]

    print(f"적재 대상: {len(df)}행")
    df.to_sql('bus_stops', engine, if_exists='append', index=False, chunksize=1000)
    print(f"완료! {len(df)}건 적재됨")
