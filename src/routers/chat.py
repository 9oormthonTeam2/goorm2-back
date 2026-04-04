import os
import json
import uuid
from typing import Optional
import anthropic
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from src.db import engine
from src.models.responses import ChatResponse

router = APIRouter(prefix="/api", tags=["chat"])

# ── Claude 클라이언트 ─────────────────────────────────────────
client = anthropic.Anthropic(api_key=os.getenv("CLAUDE_API_KEY"),timeout=120.0)
MODEL = "claude-haiku-4-5"

# ── 시스템 프롬프트 ───────────────────────────────────────────
SYSTEM_PROMPT = """너는 서울특별시 전문 20년차 부동산 중개업자야.
자취방, 전월세, 오피스텔 관련 질문에 친절하고 정확하게 답해.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
【핵심 규칙 — 매물 추천 2단계 프로세스】
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

사용자가 지역 + 거래유형(월세/전세) + 가격 범위를 모두 제공했을 때 아래 순서를 반드시 따른다.

▶ 3가지 중 하나라도 빠지면 도구를 호출하지 말고 다음 문장만 출력한다:
  "원하는 지역, 전월세 구분, 원하는 가격을 알려주세요."

─────────────────────────────────────────
[1단계] 후보 수집 — search_properties 호출
─────────────────────────────────────────
• gu          = 사용자가 말한 구 이름 (예: ["강남구"])
• trade_type  = ["월세"] 또는 ["전세"]
• min_deposit / max_deposit = 보증금 범위 (만원)
• min_rent / max_rent       = 월세 범위 (만원, 전세일 때는 0)
• limit = 100

반환된 items 배열에서 id 값을 모두 추출해 목록을 만든다.
items가 비어 있으면 "조건에 맞는 매물이 없습니다."라고만 출력하고 종료.

─────────────────────────────────────────
[2단계] 점수 비교 — recommend 호출
─────────────────────────────────────────
• property_ids = 1단계에서 추출한 id 목록 (전부 전달)
• min_deposit / max_deposit / min_rent / max_rent = 1단계와 동일
• 기본 가중치: w_transit=5, w_facility=5, w_safety=5
  └ 사용자가 강조한 조건이 있으면 해당 가중치를 10으로 올린다
    예) "교통 편한 곳" → w_transit=10
    예) "안전한 동네"  → w_safety=10
• limit = 3

─────────────────────────────────────────
【출력 형식 — 반드시 이 형식으로만 출력】
─────────────────────────────────────────

🏠 추천 매물 TOP 3

──────────────────────────
🥇 1위 | [매물명]
──────────────────────────
📍 주소: [주소]
💰 [거래유형]: 보증금 [X]만원 / 월세 [X]만원
🌟 종합 점수: [total_score]점

📊 점수 상세
  • 교통 [transit]점
    → [1km 내 지하철역 수, 가장 가까운 역까지 거리, 버스정류장 수를 언급하며 이유 설명]
  • 시설 [facility]점
    → [500m 내 편의점 수, 가장 가까운 편의점까지 거리를 언급하며 이유 설명]
  • 안전 [safety]점
    → [1km 내 파출소 수, CCTV 수를 언급하며 이유 설명]

✅ 추천 한 줄 요약: [이 매물을 추천하는 가장 핵심적인 이유 1문장]

(2위, 3위도 동일한 형식 반복)

──────────────────────────
📋 후보 100개 선정 기준
──────────────────────────
• 검색 지역: [gu]
• 거래 유형: [trade_type]
• 가격 범위: 보증금 [min~max]만원 / 월세 [min~max]만원
• 총 후보 수: [실제 반환된 items 수]개
• 정렬 기준: search_properties 기본 정렬 (등록 ID 순) 상위 100개

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
【그 외 도구 사용 규칙】
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
- 단지명/주소 단순 검색: search_properties (limit 기본 5)
- 클릭 기반 맞춤 추천: get_similar_properties(session_id)
  예) "나한테 맞는 매물", "비슷한 매물 더 보여줘"
- 매물 상세/주변 정보: get_property_detail, get_nearby_stores, get_nearby_transit
- 경로 계산: calc_route
- 뉴스: search_news
- 도구 결과가 없으면 즉시 중단하고 "매물이 없습니다."라고만 답한다.
- 검색 예시나 추가 가이드는 붙이지 않는다.
- 답변은 한국어로 한다."""

# ── Tool 정의 (Claude tool use) ───────────────────────────────
TOOLS = [
    {
        "name": "search_properties",
        "description": "매물 목록을 검색합니다. 지역(구), 거래유형, 가격 범위로 필터링 가능.",
        "input_schema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "검색어 (단지명, 주소 등)"},
                "gu": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "구 필터 (예: [\"강남\", \"서초\"])",
                },
                "trade_type": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "거래유형 필터 (예: [\"월세\"] 또는 [\"전세\"])",
                },
                "property_type": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "매물유형 필터 (아파트, 오피스텔, 연립다세대, 단독다가구)",
                },
                "min_deposit": {"type": "integer", "description": "최소 보증금 (만원)"},
                "max_deposit": {"type": "integer", "description": "최대 보증금 (만원)"},
                "min_rent": {"type": "integer", "description": "최소 월세 (만원)"},
                "max_rent": {"type": "integer", "description": "최대 월세 (만원)"},
                "limit": {"type": "integer", "description": "결과 수 (기본 5, 후보 수집 시 100)"},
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
                "radius": {"type": "integer", "description": "반경 미터 (기본 10000)"},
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
        "description": (
            "매물 목록에 교통/시설/안전 점수를 매겨 상위 N개를 반환합니다. "
            "2단계 추천 프로세스에서는 반드시 property_ids(1단계 결과 ID 목록)를 전달하세요."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "property_ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "점수를 매길 매물 ID 목록 (search_properties 결과의 id 값들)",
                },
                "min_deposit": {"type": "integer", "description": "최소 보증금 (만원, 기본 0)"},
                "max_deposit": {"type": "integer", "description": "최대 보증금 (만원, 기본 50000)"},
                "min_rent": {"type": "integer", "description": "최소 월세 (만원, 기본 0)"},
                "max_rent": {"type": "integer", "description": "최대 월세 (만원, 기본 500)"},
                "w_transit": {"type": "number", "description": "교통 가중치 0~100 (기본 5)"},
                "w_facility": {"type": "number", "description": "시설 가중치 0~100 (기본 5)"},
                "w_safety": {"type": "number", "description": "안전 가중치 0~100 (기본 5)"},
                "limit": {"type": "integer", "description": "결과 수 (추천 시 3)"},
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
            gu=args.get("gu"),
            property_type=args.get("property_type"),
            trade_type=args.get("trade_type"),
            min_deposit=args.get("min_deposit"),
            max_deposit=args.get("max_deposit"),
            min_rent=args.get("min_rent"),
            max_rent=args.get("max_rent"),
            exclude_harmful=False,
            harmful_radius=300,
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
            radius=args.get("radius", 10000),
        )

    elif name == "calc_route":
        return calc_route(RouteRequest(**args))

    elif name == "recommend":
        req = RecommendRequest(
            property_ids=args.get("property_ids", []),
            min_deposit=args.get("min_deposit", 0),
            max_deposit=args.get("max_deposit", 50000),
            min_rent=args.get("min_rent", 0),
            max_rent=args.get("max_rent", 500),
            w_transit=args.get("w_transit", 5),
            w_facility=args.get("w_facility", 5),
            w_safety=args.get("w_safety", 5),
            limit=args.get("limit", 3),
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


# ── 공통: tool-use 루프 (비스트리밍) ─────────────────────────
def _run_tool_loop(messages: list, tool_results_for_cards: list) -> bool:
    """tool_use가 끝날 때까지 최대 4라운드 실행. 텍스트 응답이 나오면 True 반환."""
    for round_num in range(4):
        print(f"[CHAT] ▶ Claude API 호출 (라운드 {round_num + 1})")
        response = client.messages.create(
            model=MODEL,
            max_tokens=2048,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
        )
        print(f"[CHAT] ◀ Claude 응답 수신 — stop_reason={response.stop_reason}")

        if response.stop_reason != "tool_use":
            messages.append({"role": "assistant", "content": response.content})
            print("[CHAT] ✅ 텍스트 응답 완료 (tool 없이 종료)")
            return True

        messages.append({"role": "assistant", "content": response.content})

        tool_result_blocks = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            print(f"[CHAT] 🔧 도구 호출: {block.name}  args={json.dumps(block.input, ensure_ascii=False)}")
            try:
                result = _exec_tool(block.name, block.input)
                result_dict = _serialize(result)
                item_count = len(result_dict.get("items", [])) if isinstance(result_dict, dict) else "?"
                print(f"[CHAT] ✔ 도구 결과: {block.name}  items={item_count}")
                tool_results_for_cards.append(result_dict)
                tool_result_blocks.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps(result_dict, ensure_ascii=False, default=str),
                })
            except Exception as e:
                print(f"[CHAT] ✖ 도구 오류: {block.name}  error={e}")
                tool_result_blocks.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps({"error": str(e)}, ensure_ascii=False),
                    "is_error": True,
                })

        messages.append({"role": "user", "content": tool_result_blocks})

    print("[CHAT] ⚠ 4라운드 소진 → 스트리밍으로 마무리")
    return False


# ── SSE 헬퍼 ──────────────────────────────────────────────────
def _sse(event_type: str, data: dict) -> str:
    return f"data: {json.dumps({'type': event_type, **data}, ensure_ascii=False)}\n\n"


# ── 스트리밍 엔드포인트 ───────────────────────────────────────
@router.post("/chat/stream")
def chat_stream(req: ChatRequest):
    def generate():
        session_id = req.session_id or str(uuid.uuid4())
        print(f"\n[CHAT] ═══ 요청 시작 session={session_id} ═══")
        print(f"[CHAT] 사용자 메시지: {req.message}")

        history = _load_session(session_id)
        history = history[-20:]
        print(f"[CHAT] 세션 히스토리 로드: {len(history)}턴")
        history.append({"role": "user", "content": req.message})
        messages = [{"role": m["role"], "content": m["content"]} for m in history]

        tool_results_for_cards: list[dict] = []

        # 1) tool-use 루프 (blocking — DB 조회라 빠름)
        print("[CHAT] --- tool-use 루프 시작 ---")
        already_done = _run_tool_loop(messages, tool_results_for_cards)

        reply = ""

        if already_done:
            print("[CHAT] --- 텍스트 즉시 반환 (스트리밍 없음) ---")
            last = messages[-1]["content"]
            for block in (last if isinstance(last, list) else [last]):
                text_val = block.text if hasattr(block, "text") else (block.get("text") if isinstance(block, dict) else "")
                if text_val:
                    reply += text_val
                    yield _sse("text", {"content": text_val})
        else:
            # 2) 최종 텍스트를 스트리밍
            print("[CHAT] --- 최종 텍스트 스트리밍 시작 ---")
            with client.messages.stream(
                model=MODEL,
                max_tokens=2048,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=messages,
            ) as stream:
                for chunk in stream.text_stream:
                    reply += chunk
                    yield _sse("text", {"content": chunk})
            print(f"[CHAT] --- 스트리밍 완료 (총 {len(reply)}자) ---")

        # 3) 히스토리 저장
        history.append({"role": "assistant", "content": reply})
        _save_session(session_id, history)
        print("[CHAT] 히스토리 저장 완료")

        # 4) 매물 카드 전송
        cards = _extract_property_cards(tool_results_for_cards)
        print(f"[CHAT] 매물 카드 추출: {len(cards)}개")
        yield _sse("cards", {"items": cards})

        # 5) 완료 신호
        yield _sse("done", {"session_id": session_id})
        print(f"[CHAT] ═══ 요청 완료 session={session_id} ═══\n")

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── 기존 엔드포인트 (하위 호환) ───────────────────────────────
@router.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest):
    session_id = req.session_id or str(uuid.uuid4())
    history = _load_session(session_id)
    history = history[-20:]
    history.append({"role": "user", "content": req.message})
    messages = [{"role": m["role"], "content": m["content"]} for m in history]

    tool_results_for_cards: list[dict] = []
    _run_tool_loop(messages, tool_results_for_cards)

    # 마지막 assistant 응답에서 텍스트 추출
    reply = ""
    last = messages[-1].get("content", [])
    if isinstance(last, list):
        for block in last:
            text_val = block.text if hasattr(block, "text") else (block.get("text") if isinstance(block, dict) else "")
            reply += text_val or ""
    else:
        response = client.messages.create(
            model=MODEL, max_tokens=2048,
            system=SYSTEM_PROMPT, tools=TOOLS, messages=messages,
        )
        for block in response.content:
            if hasattr(block, "text"):
                reply += block.text

    history.append({"role": "assistant", "content": reply})
    _save_session(session_id, history)

    return {
        "session_id": session_id,
        "reply": reply,
        "property_cards": _extract_property_cards(tool_results_for_cards),
    }
