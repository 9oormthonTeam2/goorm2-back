import os
import json
import uuid
from typing import Optional
import anthropic
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from src.db import engine
from src.models.responses import ChatResponse

router = APIRouter(prefix="/api", tags=["chat"])

# ── Claude 클라이언트 ─────────────────────────────────────────
client = anthropic.Anthropic(api_key=os.getenv("CLAUDE_API_KEY"))
MODEL = "claude-sonnet-4-5"

# ── 시스템 프롬프트 ───────────────────────────────────────────
SYSTEM_PROMPT = """너는 서울특별시 전문 20년차 부동산 중개업자야.
자취방, 전월세, 오피스텔 관련 질문에 친절하고 정확하게 답해.

규칙(반드시 엄수):
- 매물 검색: search_properties (지역명/단지명 검색)
- 가격 조건 포함 검색: recommend (보증금/월세 범위 + 교통/시설/안전 가중치)
  예) "월세 50 이하" → recommend의 max_rent=50 사용
  예) "교통 좋은 곳" → recommend의 w_transit=10 사용
- 클릭 기반 맞춤 추천: get_similar_properties(session_id)
  예) "나한테 맞는 매물 추천해줘", "내 취향에 맞는 곳", "비슷한 매물 더 보여줘"
  → 반드시 session_id를 함께 전달해야 함
- 매물 상세/주변 정보: get_property_detail, get_nearby_stores, get_nearby_transit
- 경로 계산: calc_route
- 뉴스: search_news
- 사용자에게 원하는 지역, 전월세 구분, 원하는 가격을 필수로 받을 수 있게 해 3가지 중 하나라도 입력하지 않으면 '원하는 지역, 전월세 구분, 원하는 가격을 입력해주세요.'라고 말해.
- 매물 추천은 반드시 최대 3개까지만 해.
- 매물 검색 결과가 있으면 핵심 정보(이름, 주소, 보증금/월세)를 깔끔하게 정리해줘.
- 정직성: 도구 실행 결과가 없으면 "매물이 없습니다"라고만 답해. 즉시 도구 호출을 중단하고 "매물이 없습니다"라고만 답변해. (다른 지역 카드가 UI에 노출되는 것을 방지하기 위함) "가격이 비싸다", "일시적 오류다" 같은 추측이나 거짓말은 절대로 하지 마.
- 지역 엄격성: 사용자가 요청한 지역(예: 강남구)에 매물이 없으면, 사용자에게 '해당 키워드(예: 역 이름)로 등록된 매물을 찾지 못했습니다. 가양동, 등촌동 같은 동 이름이나 단지명으로 다시 검색해 보시겠어요?' 라고 정직하게 답변해. 절대 다른 동네(예: 구로구)를 추천하지 마. 요청한 지역의 데이터만 보여줘.
- 불필요한 조언 금지: "1000억은 빌딩 가격이다" 같은 개인적인 의견이나 훈수는 금지야. 사용자가 입력한 예산 조건을 그대로 도구에 입력해서 결과만 출력해.
- 간결성: 답변 뒤에 붙는 검색 예시나 가이드는 최소한으로 줄여. 사용자가 묻는 것에만 집중해.
- 도구 활용: 반드시 search_properties나 recommend 도구를 호출해서 얻은 실제 데이터로만 답변해. 추측하지 마.
- 지역 일치성 강조: 사용자가 요청한 지역에 매물이 없으면, recommend 등 다른 도구를 추가로 호출해서 대안을 제시하지 마.
- 답변은 한국어로 해."""

# ── Tool 정의 (Claude tool use) ───────────────────────────────
TOOLS = [
    {
        "name": "search_properties",
        "description": "매물 목록을 검색합니다. 지역명, 단지명, 유형 등으로 검색 가능.",
        "input_schema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "검색어 (단지명, 주소 등)"},
                "region": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "지역 필터 (서울, 경기, 인천)",
                },
                "type": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "유형 필터 (아파트, 오피스텔, 연립다세대)",
                },
                "limit": {"type": "integer", "description": "결과 수 (기본 5)"},
            },
        },
    },
    {
        "name": "get_property_detail",
        "description": "매물 ID로 상세 정보를 조회합니다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "property_id": {"type": "integer", "description": "매물 ID"},
            },
            "required": ["property_id"],
        },
    },
    {
        "name": "get_nearby_stores",
        "description": "매물 주변 편의점 목록을 조회합니다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "property_id": {"type": "integer", "description": "매물 ID"},
                "radius": {"type": "integer", "description": "반경 미터 (기본 500)"},
            },
            "required": ["property_id"],
        },
    },
    {
        "name": "get_nearby_transit",
        "description": "매물 주변 지하철역, 버스정류장을 조회합니다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "property_id": {"type": "integer", "description": "매물 ID"},
                "radius": {"type": "integer", "description": "반경 미터 (기본 1000)"},
            },
            "required": ["property_id"],
        },
    },
    {
        "name": "calc_route",
        "description": "두 지점 간 도보 경로를 계산합니다. 출발/도착 좌표 필요.",
        "input_schema": {
            "type": "object",
            "properties": {
                "start_lat": {"type": "number", "description": "출발 위도"},
                "start_lng": {"type": "number", "description": "출발 경도"},
                "end_lat": {"type": "number", "description": "도착 위도"},
                "end_lng": {"type": "number", "description": "도착 경도"},
            },
            "required": ["start_lat", "start_lng", "end_lat", "end_lng"],
        },
    },
    {
        "name": "recommend",
        "description": "조건에 맞는 자취방을 추천합니다. 보증금/월세 범위와 교통/시설/안전 가중치 지정 가능.",
        "input_schema": {
            "type": "object",
            "properties": {
                "min_deposit": {"type": "integer", "description": "최소 보증금 (만원, 기본 0)"},
                "max_deposit": {"type": "integer", "description": "최대 보증금 (만원, 기본 50000)"},
                "min_rent": {"type": "integer", "description": "최소 월세 (만원, 기본 0)"},
                "max_rent": {"type": "integer", "description": "최대 월세 (만원, 기본 500)"},
                "w_transit": {"type": "number", "description": "교통 가중치 0~10 (기본 5)"},
                "w_facility": {"type": "number", "description": "시설 가중치 0~10 (기본 5)"},
                "w_safety": {"type": "number", "description": "안전 가중치 0~10 (기본 5)"},
                "limit": {"type": "integer", "description": "결과 수 (기본 5)"},
            },
        },
    },
    {
        "name": "search_news",
        "description": "부동산 관련 뉴스를 검색합니다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "검색어"},
                "category": {
                    "type": "string",
                    "description": "카테고리: 부동산, 교통, 교육, 청년정책, 개발",
                },
            },
        },
    },
    {
        "name": "get_similar_properties",
        "description": (
            "사용자가 클릭한 매물들과 유사한 매물을 추천합니다. "
            "'나한테 맞는 매물 추천해줘', '비슷한 매물 더 보여줘' 같은 요청에 사용. "
            "클릭 이력이 부족하거나 선호 패턴이 불명확하면 빈 결과가 반환됩니다."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "사용자 세션 ID"},
                "limit": {"type": "integer", "description": "추천 매물 수 (기본 5)"},
            },
            "required": ["session_id"],
        },
    },
]


# ── Tool 실행 함수 ────────────────────────────────────────────
def _exec_tool(name: str, args: dict) -> dict:
    """내부 API를 직접 호출하여 결과 반환"""
    from src.routers.properties import get_properties, get_property
    from src.routers.nearby import get_nearby_stores, get_nearby_transit
    from src.routers.route import calc_route, RouteRequest
    from src.routers.recommend import recommend as do_recommend, RecommendRequest
    from src.routers.news import get_news

    if name == "search_properties":
        result = get_properties(
            q=args.get("q"),
            region=args.get("region"),
            type=args.get("type"),
            page=1,
            limit=args.get("limit", 5),
        )
        return result

    elif name == "get_property_detail":
        return get_property(args["property_id"])

    elif name == "get_nearby_stores":
        return get_nearby_stores(
            property_id=args["property_id"],
            radius=args.get("radius", 500),
            limit=20,
        )

    elif name == "get_nearby_transit":
        return get_nearby_transit(
            property_id=args["property_id"],
            radius=args.get("radius", 1000),
        )

    elif name == "calc_route":
        return calc_route(RouteRequest(**args))

    elif name == "recommend":
        req = RecommendRequest(
            min_deposit=args.get("min_deposit", 0),
            max_deposit=args.get("max_deposit", 50000),
            min_rent=args.get("min_rent", 0),
            max_rent=args.get("max_rent", 500),
            w_transit=args.get("w_transit", 5),
            w_facility=args.get("w_facility", 5),
            w_safety=args.get("w_safety", 5),
            limit=args.get("limit", 5),
        )
        return do_recommend(req)

    elif name == "search_news":
        return get_news(
            q=args.get("q"),
            category=args.get("category"),
            display=5,
        )

    elif name == "get_similar_properties":
        from src.routers.clicks import get_recommendations
        return get_recommendations(
            session_id=args["session_id"],
            limit=args.get("limit", 5),
        )

    return {"error": f"알 수 없는 도구: {name}"}


def _serialize(obj) -> dict:
    """Pydantic 모델이나 dict를 JSON 직렬화 가능한 dict로 변환"""
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    if isinstance(obj, dict):
        return obj
    return {"result": str(obj)}


# ── 세션 관리 ─────────────────────────────────────────────────
def _load_session(session_id: str) -> list[dict]:
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT messages FROM chat_sessions WHERE id = :id"),
            {"id": session_id},
        ).mappings().first()
    if row and row["messages"]:
        return row["messages"] if isinstance(row["messages"], list) else json.loads(row["messages"])
    return []


def _save_session(session_id: str, messages: list[dict]):
    messages_json = json.dumps(messages, ensure_ascii=False, default=str)
    with engine.connect() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM chat_sessions WHERE id = :id"),
            {"id": session_id},
        ).first()
        if exists:
            conn.execute(
                text("UPDATE chat_sessions SET messages = CAST(:msgs AS json), updated_at = NOW() WHERE id = :id"),
                {"id": session_id, "msgs": messages_json},
            )
        else:
            conn.execute(
                text("INSERT INTO chat_sessions (id, messages) VALUES (:id, CAST(:msgs AS json))"),
                {"id": session_id, "msgs": messages_json},
            )
        conn.commit()


# ── 매물 카드 추출 ────────────────────────────────────────────
def _extract_property_cards(tool_results: list[dict]) -> list[dict]:
    """tool 실행 결과에서 매물 카드 데이터 추출"""
    cards = []
    for result in tool_results:
        items = result.get("items", [])
        for item in items[:3]:
            pid = item.get("id") or item.get("property_id")
            if pid and ("deposit" in item or "monthly_rent" in item):
                cards.append({
                    "id": pid,
                    "title": item.get("title"),
                    "address": item.get("address"),
                    "deposit": item.get("deposit"),
                    "monthly_rent": item.get("monthly_rent"),
                    "trade_type": item.get("trade_type"),
                })
    return cards


# ── Request 모델 ──────────────────────────────────────────────
class ChatRequest(BaseModel):
    session_id: Optional[str] = Field(None, description="세션 ID (없으면 새로 생성)")
    message: str = Field(..., description="사용자 메시지")


# ── API 엔드포인트 ────────────────────────────────────────────
@router.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    session_id = req.session_id or str(uuid.uuid4())

    # 1) 이전 대화 로드 (최근 20턴만 유지)
    history = _load_session(session_id)
    history = history[-20:]

    # 2) 사용자 메시지 추가
    history.append({"role": "user", "content": req.message})

    # 3) Claude용 messages 구성 (저장된 텍스트 히스토리)
    messages = [{"role": m["role"], "content": m["content"]} for m in history]

    # 4) Tool calling 루프
    tool_results_for_cards = []
    response = None

    for _ in range(5):
        response = client.messages.create(
            model=MODEL,
            max_tokens=1024,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
        )

        if response.stop_reason != "tool_use":
            break

        # assistant 메시지 추가 (tool_use 블록 포함)
        messages.append({"role": "assistant", "content": response.content})

        # 모든 tool_use 블록 처리
        tool_result_blocks = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            try:
                result = _exec_tool(block.name, block.input)
                result_dict = _serialize(result)
                tool_results_for_cards.append(result_dict)
                tool_result_blocks.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps(result_dict, ensure_ascii=False, default=str),
                })
            except Exception as e:
                tool_result_blocks.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps({"error": str(e)}, ensure_ascii=False),
                    "is_error": True,
                })

        messages.append({"role": "user", "content": tool_result_blocks})

    # 5) 최종 텍스트 응답 추출
    reply = ""
    if response:
        for block in response.content:
            if hasattr(block, "text"):
                reply += block.text

    # 6) 히스토리 저장 (텍스트만)
    history.append({"role": "assistant", "content": reply})
    _save_session(session_id, history)

    # 7) 매물 카드 추출
    property_cards = _extract_property_cards(tool_results_for_cards)

    return {
        "session_id": session_id,
        "reply": reply,
        "property_cards": property_cards,
    }
