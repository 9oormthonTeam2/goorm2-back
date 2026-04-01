from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import text
from typing import Optional
from src.db import engine
from src.models.responses import StoresResponse, TransitResponse, FacilitiesResponse

router = APIRouter(prefix="/api", tags=["nearby"])


def _get_property_coords(conn, property_id: int):
    row = conn.execute(
        text("SELECT latitude, longitude FROM properties WHERE id = :id"),
        {"id": property_id},
    ).mappings().first()
    if not row or row["latitude"] is None:
        raise HTTPException(status_code=404, detail="매물을 찾을 수 없거나 좌표가 없습니다.")
    return float(row["latitude"]), float(row["longitude"])


# ══════════════════════════════════════════════════════════
# GET /api/properties/{id}/stores  — 주변 편의점
# ══════════════════════════════════════════════════════════
@router.get("/properties/{property_id}/stores", response_model=StoresResponse)
def get_nearby_stores(
    property_id: int,
    radius: int = Query(500, ge=100, le=3000, description="반경 (미터)"),
    limit: int = Query(20, ge=1, le=100),
):
    with engine.connect() as conn:
        lat, lng = _get_property_coords(conn, property_id)

        rows = conn.execute(
            text("""
                SELECT
                    id, store_nm, address,
                    latitude, longitude,
                    ROUND(ST_Distance(
                        geog,
                        ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography
                    )::numeric, 0) AS distance_m
                FROM convenience_stores
                WHERE ST_DWithin(
                    geog,
                    ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography,
                    :radius
                )
                ORDER BY distance_m
                LIMIT :limit
            """),
            {"lat": lat, "lng": lng, "radius": radius, "limit": limit},
        ).mappings().all()

    return {
        "property_id": property_id,
        "radius_m": radius,
        "total": len(rows),
        "items": [dict(r) for r in rows],
    }


# ══════════════════════════════════════════════════════════
# GET /api/properties/{id}/transit  — 주변 교통
# ══════════════════════════════════════════════════════════
@router.get("/properties/{property_id}/transit", response_model=TransitResponse)
def get_nearby_transit(
    property_id: int,
    radius: int = Query(1000, ge=100, le=5000, description="반경 (미터)"),
):
    with engine.connect() as conn:
        lat, lng = _get_property_coords(conn, property_id)

        subway_rows = conn.execute(
            text("""
                SELECT
                    station_nm, line,
                    latitude::float, longitude::float,
                    ROUND(ST_Distance(
                        geog,
                        ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography
                    )::numeric, 0) AS distance_m
                FROM subway_stations
                WHERE ST_DWithin(
                    geog,
                    ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography,
                    :radius
                )
                ORDER BY distance_m
            """),
            {"lat": lat, "lng": lng, "radius": radius},
        ).mappings().all()

        bus_rows = conn.execute(
            text("""
                SELECT
                    stop_nm,
                    latitude, longitude,
                    ROUND(ST_Distance(
                        geog,
                        ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography
                    )::numeric, 0) AS distance_m
                FROM bus_stops
                WHERE ST_DWithin(
                    geog,
                    ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography,
                    :radius
                )
                ORDER BY distance_m
                LIMIT 30
            """),
            {"lat": lat, "lng": lng, "radius": radius},
        ).mappings().all()

    return {
        "property_id": property_id,
        "radius_m": radius,
        "subway": [dict(r) for r in subway_rows],
        "bus": [dict(r) for r in bus_rows],
    }


# ══════════════════════════════════════════════════════════
# GET /api/map/facilities  — 지도 범위 내 시설 마커
# ══════════════════════════════════════════════════════════
@router.get("/map/facilities", response_model=FacilitiesResponse)
def get_map_facilities(
    sw_lat: float = Query(..., description="남서 위도"),
    sw_lng: float = Query(..., description="남서 경도"),
    ne_lat: float = Query(..., description="북동 위도"),
    ne_lng: float = Query(..., description="북동 경도"),
    type: Optional[str] = Query(None, description="stores | transit | police | (생략=전체)"),
    limit: int = Query(200, ge=1, le=1000),
):
    # bbox를 PostGIS Envelope로 생성
    bbox_geog = "ST_MakeEnvelope(:sw_lng, :sw_lat, :ne_lng, :ne_lat, 4326)::geography"
    bbox = {"sw_lat": sw_lat, "sw_lng": sw_lng, "ne_lat": ne_lat, "ne_lng": ne_lng}
    result: dict = {}

    with engine.connect() as conn:
        if type in (None, "stores"):
            rows = conn.execute(
                text(f"""
                    SELECT id, store_nm AS name, address,
                           latitude, longitude,
                           'store' AS category
                    FROM convenience_stores
                    WHERE geog && {bbox_geog}
                    LIMIT :limit
                """),
                {**bbox, "limit": limit},
            ).mappings().all()
            result["stores"] = [dict(r) for r in rows]

        if type in (None, "transit"):
            subway = conn.execute(
                text(f"""
                    SELECT station_nm AS name, line,
                           latitude::float, longitude::float,
                           'subway' AS category
                    FROM subway_stations
                    WHERE geog && {bbox_geog}
                """),
                bbox,
            ).mappings().all()

            bus = conn.execute(
                text(f"""
                    SELECT stop_nm AS name,
                           latitude, longitude,
                           'bus' AS category
                    FROM bus_stops
                    WHERE geog && {bbox_geog}
                    LIMIT :limit
                """),
                {**bbox, "limit": limit},
            ).mappings().all()

            result["transit"] = [dict(r) for r in subway] + [dict(r) for r in bus]

        if type in (None, "police"):
            rows = conn.execute(
                text(f"""
                    SELECT id, facility_nm AS name, facility_type,
                           address, latitude, longitude,
                           'police' AS category
                    FROM facilities
                    WHERE geog && {bbox_geog}
                    LIMIT :limit
                """),
                {**bbox, "limit": limit},
            ).mappings().all()
            result["police"] = [dict(r) for r in rows]

    return result
