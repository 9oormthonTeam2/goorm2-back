import os
from elasticsearch import Elasticsearch
from dotenv import load_dotenv

load_dotenv()

es = Elasticsearch(os.getenv("ES_URL", "http://localhost:9200"))

PROPERTIES_INDEX = "properties"

PROPERTIES_MAPPING = {
    "mappings": {
        "properties": {
            "property_id":      {"type": "integer"},
            "deposit":          {"type": "float"},
            "monthly_rent":     {"type": "float"},
            "exclusive_area":   {"type": "float"},
            "floor":            {"type": "float"},
            "score_facility":   {"type": "float"},
            "score_safety":     {"type": "float"},
            "score_harmful":    {"type": "float"},
            "building_age":     {"type": "float"},
            "property_type":    {"type": "keyword"},    # 원본값 보존
            # 위치 (표시용 · 기타 지역 쿼리용)
            "latitude":         {"type": "float"},
            "longitude":        {"type": "float"},
            # 지하철역 필드 — 위치 필터링 담당
            "nearest_station":  {"type": "keyword"},    # 예: "강남역"
            "station_location": {"type": "geo_point"},  # 역 위경도
            # 9차원 특성 벡터
            # [deposit, monthly_rent, exclusive_area, floor,
            #  score_facility, score_safety, score_harmful,
            #  building_age, property_type_encoded]
            "feature_vec": {
                "type": "dense_vector",
                "dims": 9,
            },
        }
    }
}


def init_index():
    """properties 인덱스가 없으면 생성"""
    import warnings
    warnings.filterwarnings("ignore", category=DeprecationWarning, module="elasticsearch")

    if not es.indices.exists(index=PROPERTIES_INDEX):
        es.indices.create(index=PROPERTIES_INDEX, body=PROPERTIES_MAPPING)
        print(f"[ES] '{PROPERTIES_INDEX}' 인덱스 생성 완료")
    else:
        print(f"[ES] '{PROPERTIES_INDEX}' 인덱스 이미 존재")


if __name__ == "__main__":
    init_index()
