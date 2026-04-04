import os
import json
import uuid
from typing import Optional
from google import genai
from google.genai import types
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from src.db import engine
from src.models.responses import ChatResponse

router = APIRouter(prefix="/api", tags=["chat"])

# ── Gemini 클라이언트 ─────────────────────────────────────────
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
MODEL = "gemini-2.5-flash"

# ── 시스템 프롬프트 ───────────────────────────────────────────
SYSTEM_PROMPT = """너는 HandAsset의 부동산 AI 어시스턴트 '홈즈'야.
자취방, 전월세, 오피스텔 관련 질문에 친절하고 정확하게 답해.

규칙:
- 사용자 질문에 반드시 도구를 호출해서 실제 데이터 기반으로 답변해. 추측하지 마.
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
- 매물 검색 결과가 있으면 핵심 정보(이름, 주소, 보증금/월세)를 깔끔하게 정리해줘.
- 답변은 한국어로 해."""

# ── Tool 정의 (Gemini function calling) ───────────────────────
TOOLS = types.Tool(function_declarations=[
    types.FunctionDeclaration(
        name="search_properties",
        description="매물 목록을 검색합니다. 지역명, 단지명, 유형 등으로 검색 가능.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "q": types.Schema(type="STRING", description="검색어 (단지명, 주소 등)"),
                "region": types.Schema(
                    type="ARRAY", items=types.Schema(type="STRING"),
                    description="지역 필터 (서울, 경기, 인천)",
                ),
                "type": types.Schema(
                    type="ARRAY", items=types.Schema(type="STRING"),
                    description="유형 필터 (아파트, 오피스텔, 연립다세대)",
                ),
                "limit": types.Schema(type="INTEGER", description="결과 수 (기본 5)"),
            },
        ),
    ),
    types.FunctionDeclaration(
        name="get_property_detail",
        description="매물 ID로 상세 정보를 조회합니다.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "property_id": types.Schema(type="INTEGER", description="매물 ID"),
            },
            required=["property_id"],
        ),
    ),
    types.FunctionDeclaration(
        name="get_nearby_stores",
        description="매물 주변 편의점 목록을 조회합니다.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "property_id": types.Schema(type="INTEGER", description="매물 ID"),
                "radius": types.Schema(type="INTEGER", description="반경 미터 (기본 500)"),
            },
            required=["property_id"],
        ),
    ),
    types.FunctionDeclaration(
        name="get_nearby_transit",
        description="매물 주변 지하철역, 버스정류장을 조회합니다.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "property_id": types.Schema(type="INTEGER", description="매물 ID"),
                "radius": types.Schema(type="INTEGER", description="반경 미터 (기본 1000)"),
            },
            required=["property_id"],
        ),
    ),
    types.FunctionDeclaration(
        name="calc_route",
        description="두 지점 간 도보 경로를 계산합니다. 출발/도착 좌표 필요.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "start_lat": types.Schema(type="NUMBER", description="출발 위도"),
                "start_lng": types.Schema(type="NUMBER", description="출발 경도"),
                "end_lat": types.Schema(type="NUMBER", description="도착 위도"),
                "end_lng": types.Schema(type="NUMBER", description="도착 경도"),
            },
            required=["start_lat", "start_lng", "end_lat", "end_lng"],
        ),
    ),
    types.FunctionDeclaration(
        name="recommend",
        description="조건에 맞는 자취방을 추천합니다. 보증금/월세 범위와 교통/시설/안전 가중치 지정 가능.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "min_deposit": types.Schema(type="INTEGER", description="최소 보증금 (만원, 기본 0)"),
                "max_deposit": types.Schema(type="INTEGER", description="최대 보증금 (만원, 기본 50000)"),
                "min_rent": types.Schema(type="INTEGER", description="최소 월세 (만원, 기본 0)"),
                "max_rent": types.Schema(type="INTEGER", description="최대 월세 (만원, 기본 500)"),
                "w_transit": types.Schema(type="NUMBER", description="교통 가중치 0~10 (기본 5)"),
                "w_facility": types.Schema(type="NUMBER", description="시설 가중치 0~10 (기본 5)"),
                "w_safety": types.Schema(type="NUMBER", description="안전 가중치 0~10 (기본 5)"),
                "limit": types.Schema(type="INTEGER", description="결과 수 (기본 5)"),
            },
        ),
    ),
    types.FunctionDeclaration(
        name="search_news",
        description="부동산 관련 뉴스를 검색합니다.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "q": types.Schema(type="STRING", description="검색어"),
                "category": types.Schema(
                    type="STRING",
                    description="카테고리: 부동산, 교통, 교육, 청년정책, 개발",
                ),
            },
        ),
    ),
    types.FunctionDeclaration(
        name="get_similar_properties",
        description=(
            "사용자가 클릭한 매물들과 유사한 매물을 추천합니다. "
            "'나한테 맞는 매물 추천해줘', '비슷한 매물 더 보여줘' 같은 요청에 사용. "
            "클릭 이력이 부족하거나 선호 패턴이 불명확하면 빈 결과가 반환됩니다."
        ),
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "session_id": types.Schema(type="STRING", description="사용자 세션 ID"),
                "limit": types.Schema(type="INTEGER", description="추천 매물 수 (기본 5)"),
            },
            required=["session_id"],
        ),
    ),
])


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
            # 일반 매물 검색 결과 (id 키)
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

    # 3) Gemini용 contents 변환
    contents = []
    for msg in history:
        role = "user" if msg["role"] == "user" else "model"
        contents.append(types.Content(
            role=role,
            parts=[types.Part.from_text(text=msg["content"])],
        ))

    # 4) Gemini API 호출
    response = client.models.generate_content(
        model=MODEL,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            tools=[TOOLS],
        ),
    )

    # 5) Function calling 루프
    tool_results_for_cards = []
    max_iterations = 5
    iteration = 0

    while iteration < max_iterations:
        iteration += 1
        part = response.candidates[0].content.parts[0]

        if not part.function_call:
            break

        # tool 실행
        fn_name = part.function_call.name
        fn_args = dict(part.function_call.args) if part.function_call.args else {}

        try:
            result = _exec_tool(fn_name, fn_args)
            result_dict = _serialize(result)
            tool_results_for_cards.append(result_dict)
        except HTTPException as e:
            result_dict = {"error": e.detail}
        except Exception as e:
            result_dict = {"error": str(e)}

        # tool 결과를 Gemini에게 전달
        response = client.models.generate_content(
            model=MODEL,
            contents=contents + [
                response.candidates[0].content,
                types.Content(
                    role="user",
                    parts=[types.Part.from_function_response(
                        name=fn_name,
                        response=result_dict,
                    )],
                ),
            ],
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                tools=[TOOLS],
            ),
        )

    # 6) 최종 응답 추출
    reply = response.candidates[0].content.parts[0].text or ""

    # 7) 히스토리 저장
    history.append({"role": "assistant", "content": reply})
    _save_session(session_id, history)

    # 8) 매물 카드 추출
    property_cards = _extract_property_cards(tool_results_for_cards)

    return {
        "session_id": session_id,
        "reply": reply,
        "property_cards": property_cards,
    }
