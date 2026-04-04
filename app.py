import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware

from src.routers import items, properties, nearby, route, recommend, chat, news, clicks

load_dotenv()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # ── startup: ES 인덱스 + click_events 테이블 보장 ──
    from src.es import init_index
    from src.routers.clicks import ensure_click_events_table
    init_index()
    ensure_click_events_table()
    yield


app = FastAPI(title="HandAsset API", version="1.0.0", lifespan=lifespan)

origins = [
    "http://localhost:3000",
    # "https://handasset.vercel.app" : 추후 추가
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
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
