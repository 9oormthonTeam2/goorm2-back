import requests

HEADERS = {
    "User-Agent":   "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36",
    "Origin":       "https://www.zigbang.com",
    "Referer":      "https://www.zigbang.com/",
    "Accept":       "application/json, text/plain, */*",
    "Content-Type": "application/json"
}


def fetch_items(danji_id):
    list_url = (
        f"https://apis.zigbang.com/house/property/v1/items/officetels/{danji_id}"
        "?salesPriceMin=0&depositMin=0&rentMin=0"
    )
    list_res = requests.get(list_url, headers=HEADERS, timeout=10)

    if list_res.status_code != 200:
        return None

    items_data = list_res.json().get('items', [])
    item_ids = [i.get('id') for i in items_data if i.get('id')]

    print(f"매물 ID 수 (단지 {danji_id}): {len(item_ids)}")
    if not item_ids:
        return []

    detail_res = requests.post(
        "https://apis.zigbang.com/house/property/v1/items/list",
        headers=HEADERS,
        json={"itemIds": item_ids[:100]},
        timeout=10
    )
    items = detail_res.json().get('items', [])
    print(f"상세 매물 수: {len(items)}")

    result = []
    for item in items:
        if not item.get('rent') or item.get('rent') == 0:
            continue

        floor_raw = str(item.get('floor') or '0')
        floor_map = {'저': 2, '중': 7, '고': 14}
        floor = floor_map.get(floor_raw,
                              int(floor_raw) if floor_raw.isdigit() else 5)

        exclusive = item.get('전용면적') or {}
        exclusive_area = (float(exclusive.get('m2', 0))
                          if isinstance(exclusive, dict)
                          else float(item.get('size_m2') or 0))

        result.append({
            'item_id':        item.get('item_id'),
            'title':          item.get('title', ''),
            'address':        item.get('addressOrigin', {}).get('fullText', ''),
            'exclusive_area': exclusive_area,
            'floor':          floor,
            'deposit':        int(item.get('deposit') or 0),
            'monthly_rent':   int(item.get('rent') or 0),
            'lat':            item.get('location', {}).get('lat'),
            'lng':            item.get('location', {}).get('lng'),
            'url': f"https://www.zigbang.com/home/officetel/items/{item.get('item_id')}"
        })

    return result
