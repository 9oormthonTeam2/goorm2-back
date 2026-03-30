import os
import re
import httpx
from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text
from typing import Optional
from src.db import engine
from src.models.responses import NewsResponse, PropertyNewsResponse

router = APIRouter(prefix="/api", tags=["news"])

NAVER_NEWS_URL = "https://openapi.naver.com/v1/search/news.json"

CATEGORY_QUERIES = {
    "부동산": "부동산 전세 매매",
    "교통":   "서울 교통 지하철 버스",
    "교육":   "학군 교육 학교",
    "청년정책": "청년주택 청년 정책",
    "개발":   "재개발 재건축 도시개발",
}

_TAG = re.compile(r"<[^>]+>")


def _naver_search(query: str, display: int = 10) -> list[dict]:
    client_id     = os.getenv("NAVER_NEWS_CLIENT_ID")
    client_secret = os.getenv("NAVER_NEWS_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise HTTPException(status_code=500, detail="네이버 API 키가 설정되지 않았습니다.")

    headers = {
        "X-Naver-Client-Id":     client_id,
        "X-Naver-Client-Secret": client_secret,
    }
    try:
        resp = httpx.get(
            NAVER_NEWS_URL,
            headers=headers,
            params={"query": query, "display": display, "sort": "date"},
            timeout=10,
        )
        resp.raise_for_status()
    except httpx.HTTPStatusError as e:
        raise HTTPException(status_code=502, detail=f"네이버 API 오류: {e.response.text}")
    except httpx.RequestError as e:
        raise HTTPException(status_code=502, detail=f"네이버 API 연결 실패: {str(e)}")

    return [
        {
            "title":        _TAG.sub("", item.get("title", "")),
            "description":  _TAG.sub("", item.get("description", "")),
            "url":          item.get("link", ""),
            "source":       item.get("originallink", ""),
            "published_at": item.get("pubDate", ""),
        }
        for item in resp.json().get("items", [])
    ]


# ══════════════════════════════════════════════════════════
# GET /api/news  — 뉴스 목록
# ══════════════════════════════════════════════════════════
@router.get("/news", response_model=NewsResponse)
def get_news(
    q:        Optional[str] = Query(None, description="검색어 (직접 입력)"),
    category: Optional[str] = Query(None, description="부동산 | 교통 | 교육 | 청년정책 | 개발"),
    display:  int           = Query(10, ge=1, le=100),
):
    if q:
        query = q
    elif category and category in CATEGORY_QUERIES:
        query = CATEGORY_QUERIES[category]
    else:
        query = "부동산 전세 매매"

    items = _naver_search(query, display=display)
    return {"query": query, "total": len(items), "items": items}


# ══════════════════════════════════════════════════════════
# GET /api/properties/{id}/news  — 매물 관련 뉴스
# ══════════════════════════════════════════════════════════
@router.get("/properties/{property_id}/news", response_model=PropertyNewsResponse)
def get_property_news(
    property_id: int,
    display: int = Query(5, ge=1, le=20),
):
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT title, address FROM properties WHERE id = :id"),
            {"id": property_id},
        ).mappings().first()

    if not row:
        raise HTTPException(status_code=404, detail="매물을 찾을 수 없습니다.")

    title   = row["title"] or ""
    address = row["address"] or ""

    # 주소에서 구 추출 (예: "서울특별시 강남구 ..." → "강남구")
    gu = next((p for p in address.split() if p.endswith("구")), "")
    query = f"{title} {gu} 부동산".strip()

    items = _naver_search(query, display=display)
    return {"property_id": property_id, "query": query, "total": len(items), "items": items}
