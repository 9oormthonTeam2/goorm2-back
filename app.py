import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware

from src.routers import items, properties, nearby, route, recommend, chat, news, clicks

load_dotenv()


def ensure_spatial_indexes():
    """PostGIS 공간 인덱스 생성 (없을 때만)"""
    from sqlalchemy import text
    from src.db import engine

    indexes = [
        ("idx_properties_geog",        "properties",        "geog"),
        ("idx_subway_stations_geog",   "subway_stations",   "geog"),
        ("idx_bus_stops_geog",         "bus_stops",         "geog"),
        ("idx_convenience_stores_geog","convenience_stores","geog"),
        ("idx_facilities_geog",        "facilities",        "geog"),
        ("idx_cctv_geog",              "cctv",              "geog"),
    ]

    with engine.connect() as conn:
        for idx_name, table, col in indexes:
            try:
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table} USING GIST({col})"
                ))
                conn.commit()
                print(f"[DB] 공간 인덱스 확인/생성: {idx_name}")
            except Exception as e:
                print(f"[DB] 인덱스 생성 건너뜀 ({idx_name}): {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # ── startup: ES 인덱스 + click_events 테이블 + 공간 인덱스 보장 ──
    from src.es import init_index
    from src.routers.clicks import ensure_click_events_table
    try:
        init_index()
    except Exception as e:
        print(f"[ES] startup 초기화 건너뜀: {e}")
    ensure_click_events_table()
    ensure_spatial_indexes()

    # ── ES 매물 벡터 인덱싱 ──
    try:
        from src.collectors.index_properties import run as index_properties
        print("[ES] 매물 벡터 인덱싱 시작...")
        index_properties()
    except Exception as e:
        print(f"[ES] 매물 인덱싱 건너뜀: {e}")

    yield


app = FastAPI(title="HandAsset API", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── 라우터 등록 ────────────────────────────────────────────
app.include_router(items.router)
app.include_router(properties.router)
app.include_router(nearby.router)
app.include_router(route.router)
app.include_router(recommend.router)
app.include_router(chat.router)
app.include_router(news.router)
app.include_router(clicks.router)


# ── 프론트엔드 ─────────────────────────────────────────────
@app.get('/', response_class=HTMLResponse)
def index(request: Request):
    html_path = Path(__file__).parent / "templates" / "templates.html"
    return HTMLResponse(content=html_path.read_text(encoding="utf-8"))


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='0.0.0.0', port=8000)
