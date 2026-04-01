import requests
import pandas as pd
from sqlalchemy import create_engine, text
import time
import os
from dotenv import load_dotenv

load_dotenv()

engine = create_engine(os.getenv('DATABASE_URL'))

# 네이버 API 키
CLIENT_ID     = os.getenv('NAVER_CLIENT_ID')
CLIENT_SECRET = os.getenv('NAVER_CLIENT_SECRET')

def geocode(address):
    url = "https://maps.apigw.ntruss.com/map-geocode/v2/geocode"
    headers = {
        "X-NCP-APIGW-API-KEY-ID": CLIENT_ID,
        "X-NCP-APIGW-API-KEY": CLIENT_SECRET
    }
    params = {"query": address}
    
    try:
        res = requests.get(url, headers=headers, params=params)
        result = res.json()
        if result['meta']['totalCount'] > 0:
            lat = float(result['addresses'][0]['y'])
            lng = float(result['addresses'][0]['x'])
            return lat, lng
    except Exception as e:
        print(f"오류: {address} → {e}")
    
    return None, None

if __name__ == '__main__':
    # 위경도가 없는 건물만 대표 주소 1건씩 추출 (중복 제거)
    with engine.connect() as conn:
        df = pd.read_sql("""
            SELECT DISTINCT ON (address)
                address
            FROM properties
            WHERE latitude IS NULL
              AND address IS NOT NULL
            ORDER BY address
        """, conn)

    print(f"총 {len(df)}개 건물 지오코딩 예정")
    success, fail = 0, 0

    for idx, row in df.iterrows():
        lat, lng = geocode(row['address'])

        if lat and lng:
            # 같은 주소의 모든 행에 일괄 업데이트
            with engine.connect() as conn:
                conn.execute(text("""
                    UPDATE properties
                    SET latitude = :lat, longitude = :lng,
                        geog = ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography
                    WHERE address = :addr
                """), {"lat": lat, "lng": lng, "addr": row['address']})
                conn.commit()
            success += 1
            print(f"✅ [{idx+1}/{len(df)}] {row['address']} → ({lat}, {lng})")
        else:
            fail += 1
            print(f"⚪ [{idx+1}/{len(df)}] {row['address']} → 결과 없음")

        time.sleep(0.1)

    print(f"\n🚀 완료! 성공: {success}건 / 실패: {fail}건")