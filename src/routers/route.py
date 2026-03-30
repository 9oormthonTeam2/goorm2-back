import os
import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from src.models.responses import RouteResponse

router = APIRouter(prefix="/api", tags=["route"])

TMAP_URL = "https://apis.openapi.sk.com/tmap/routes/pedestrian?version=1"


class RouteRequest(BaseModel):
    start_lat: float
    start_lng: float
    end_lat: float
    end_lng: float
    start_name: str = "출발지"
    end_name: str = "목적지"


# ══════════════════════════════════════════════════════════
# POST /api/route  — 도보 경로 계산 (TMAP)
# ══════════════════════════════════════════════════════════
@router.post("/route", response_model=RouteResponse)
def calc_route(req: RouteRequest):
    api_key = os.getenv("TMAP_REST_API_KEY")
    if not api_key:
        raise HTTPException(status_code=500, detail="TMAP API 키가 설정되지 않았습니다.")

    payload = {
        "startX": req.start_lng,
        "startY": req.start_lat,
        "endX":   req.end_lng,
        "endY":   req.end_lat,
        "startName": req.start_name,
        "endName":   req.end_name,
        "reqCoordType": "WGS84GEO",
        "resCoordType": "WGS84GEO",
    }
    headers = {
        "appKey": api_key,
        "Content-Type": "application/json",
    }

    try:
        resp = httpx.post(TMAP_URL, json=payload, headers=headers, timeout=10)
        resp.raise_for_status()
    except httpx.HTTPStatusError as e:
        raise HTTPException(status_code=502, detail=f"TMAP 오류: {e.response.text}")
    except httpx.RequestError as e:
        raise HTTPException(status_code=502, detail=f"TMAP 연결 실패: {str(e)}")

    data = resp.json()

    # features 배열에서 summary 추출
    features = data.get("features", [])
    if not features:
        raise HTTPException(status_code=502, detail="TMAP 응답에 경로 데이터가 없습니다.")

    props = features[0].get("properties", {})
    total_time_sec  = props.get("totalTime", 0)      # 초
    total_distance  = props.get("totalDistance", 0)  # 미터

    return {
        "walk_minutes": round(total_time_sec / 60, 1),
        "distance_m":   total_distance,
        "start": {"lat": req.start_lat, "lng": req.start_lng},
        "end":   {"lat": req.end_lat,   "lng": req.end_lng},
    }
