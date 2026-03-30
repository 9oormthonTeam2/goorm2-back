from fastapi import APIRouter, HTTPException
from src.zig_crawl import fetch_items

router = APIRouter(prefix="/api", tags=["items"])


@router.get('/items/{danji_id}')
def get_items(danji_id: int):
    """직방 단지 ID로 현재 매물 목록 조회"""
    try:
        result = fetch_items(danji_id)
        if result is None:
            raise HTTPException(status_code=404, detail='해당 단지의 매물 정보를 찾을 수 없습니다.')
        return {'items': result, 'count': len(result)}
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))
