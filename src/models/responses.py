from datetime import datetime
from pydantic import BaseModel
from typing import Optional


# ── 매물 ────────────────────────────────────────────────────

class PropertyItem(BaseModel):
    id: int
    property_type: Optional[str] = None
    title: Optional[str] = None
    address: Optional[str] = None
    exclusive_area: Optional[float] = None
    floor: Optional[int] = None
    build_year: Optional[int] = None
    deposit: Optional[int] = None
    monthly_rent: Optional[int] = None
    trade_type: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    region: Optional[str] = None
    url: Optional[str] = None


class PropertiesResponse(BaseModel):
    items: list[PropertyItem]
    total: int
    page: int
    limit: int


class RecentSummary(BaseModel):
    total_count: Optional[int] = None
    avg_monthly_rent: Optional[float] = None
    avg_deposit: Optional[float] = None
    latest_deal_ym: Optional[int] = None


class RecentTransaction(BaseModel):
    year_month: str          # "2024년 11월"
    deposit: Optional[int] = None
    monthly_rent: Optional[int] = None
    trade_type: str          # "전세" | "월세"


class PropertyDetail(PropertyItem):
    source_id: Optional[str] = None
    danji_id: Optional[int] = None
    price: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    recent_summary: Optional[RecentSummary] = None
    recent_transactions: list[RecentTransaction] = []
    jeonse_conversion_rate: Optional[float] = None   # 전월세 전환율 (%)


# ── 주변 시설 ────────────────────────────────────────────────

class StoreItem(BaseModel):
    id: int
    store_nm: Optional[str] = None
    address: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    distance_m: Optional[float] = None


class StoresResponse(BaseModel):
    property_id: int
    radius_m: int
    total: int
    items: list[StoreItem]


class SubwayItem(BaseModel):
    station_nm: Optional[str] = None
    line: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    distance_m: Optional[float] = None


class BusItem(BaseModel):
    stop_nm: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    distance_m: Optional[float] = None


class TransitResponse(BaseModel):
    property_id: int
    radius_m: int
    subway: list[SubwayItem]
    bus: list[BusItem]


# ── 지도 ────────────────────────────────────────────────────

class FacilityMarker(BaseModel):
    id: Optional[int] = None
    name: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    category: Optional[str] = None
    address: Optional[str] = None
    facility_type: Optional[str] = None
    line: Optional[str] = None


class FacilitiesResponse(BaseModel):
    stores: Optional[list[FacilityMarker]] = None
    transit: Optional[list[FacilityMarker]] = None
    police: Optional[list[FacilityMarker]] = None


# ── 경로 ────────────────────────────────────────────────────

class LatLng(BaseModel):
    lat: float
    lng: float


class RouteResponse(BaseModel):
    walk_minutes: float
    distance_m: int
    start: LatLng
    end: LatLng


# ── 뉴스 ────────────────────────────────────────────────────

class NewsItem(BaseModel):
    title: str
    description: str
    url: str
    source: str
    published_at: str


class NewsResponse(BaseModel):
    query: str
    total: int
    items: list[NewsItem]


class PropertyNewsResponse(BaseModel):
    property_id: int
    query: str
    total: int
    items: list[NewsItem]


# ── 추천 (구해줘! 자취방) ───────────────────────────────────

class ScoreDetail(BaseModel):
    transit: float
    facility: float
    safety: float

class RecommendItem(BaseModel):
    id: int
    title: Optional[str] = None
    address: Optional[str] = None
    deposit: Optional[int] = None
    monthly_rent: Optional[int] = None
    trade_type: Optional[str] = None
    exclusive_area: Optional[float] = None
    floor: Optional[int] = None
    build_year: Optional[int] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    total_score: float
    scores: ScoreDetail
    subway_walk_min: Optional[float] = None   # 가장 가까운 지하철역 도보 시간(분)
    bus_stops_500m: Optional[int] = None      # 반경 500m 내 버스정류장 수
    conv_walk_min: Optional[float] = None     # 가장 가까운 편의점 도보 시간(분)
    safety_count_500m: Optional[int] = None   # 반경 500m 내 경찰서+CCTV 수

class RecommendResponse(BaseModel):
    total: int
    weights: ScoreDetail
    items: list[RecommendItem]


# ── 클릭 기반 추천 ──────────────────────────────────────────

class SimilarRecommendItem(BaseModel):
    property_id:      int
    title:            Optional[str]   = None
    address:          Optional[str]   = None
    deposit:          Optional[int]   = None
    monthly_rent:     Optional[int]   = None
    trade_type:       Optional[str]   = None
    exclusive_area:   Optional[float] = None
    floor:            Optional[int]   = None
    latitude:         Optional[float] = None
    longitude:        Optional[float] = None
    url:              Optional[str]   = None
    nearest_station:  Optional[str]   = None
    similarity_score: float


class SimilarRecommendResponse(BaseModel):
    status:             str                        # ok | need_more_clicks | low_similarity | es_unavailable
    preferred_station:  Optional[str]   = None
    avg_similarity:     Optional[float] = None
    comment:            Optional[str]   = None     # LLM 생성 한 줄 코멘트
    items:              list[SimilarRecommendItem]


# ── 챗봇 ───────────────────────────────────────────────────

class ChatPropertyCard(BaseModel):
    id: int
    title: Optional[str] = None
    address: Optional[str] = None
    deposit: Optional[int] = None
    monthly_rent: Optional[int] = None
    trade_type: Optional[str] = None

class ChatResponse(BaseModel):
    session_id: str
    reply: str
    property_cards: list[ChatPropertyCard] = []
