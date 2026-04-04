import os
from elasticsearch import Elasticsearch
from dotenv import load_dotenv

load_dotenv()

ES_URL = os.getenv("ES_URL", "https://my-elasticsearch-project-be9041.es.us-central1.gcp.elastic.cloud:443")
es = Elasticsearch(ES_URL)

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
            "property_type":    {"type": "keyword"},
            "latitude":         {"type": "float"},
            "longitude":        {"type": "float"},
            "nearest_station":  {"type": "keyword"},
            "station_location": {"type": "geo_point"},
            "feature_vec": {
                "type": "dense_vector",
                "dims": 9,
            },
        }
    }
}

# ES 사용 가능 여부 플래그 (init_index 호출 후 설정됨)
ES_AVAILABLE = False


def init_index():
    """properties 인덱스가 없으면 생성. ES 연결 실패 시 무시하고 계속 진행."""
    global ES_AVAILABLE
    import warnings
    warnings.filterwarnings("ignore", category=DeprecationWarning, module="elasticsearch")

    try:
        if not es.ping():
            print(f"[ES] 연결 실패 ({ES_URL}) — ES 기반 기능이 비활성화됩니다.")
            return

        if not es.indices.exists(index=PROPERTIES_INDEX):
            es.indices.create(index=PROPERTIES_INDEX, body=PROPERTIES_MAPPING)
            print(f"[ES] '{PROPERTIES_INDEX}' 인덱스 생성 완료")
        else:
            print(f"[ES] '{PROPERTIES_INDEX}' 인덱스 이미 존재")

        ES_AVAILABLE = True

    except Exception as e:
        print(f"[ES] 초기화 실패: {e} — ES 기반 기능이 비활성화됩니다.")


if __name__ == "__main__":
    init_index()
