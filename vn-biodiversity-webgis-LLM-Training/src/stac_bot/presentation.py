"""Read display preferences separately from the scientific question."""
import re


_TEXT_ONLY = re.compile(r'\bchỉ\s+(?:(?:cần|muốn|lấy|cho)\s+)?(?:(?:trả\s+lời(?:\s+bằng)?|hiển\s+thị)\s+)?(?:phần\s+)?(?:text|văn\s+bản|chữ)\b', re.I)
_MAP = r'bản\s+đồ(?:\s+(?:ghi\s+nhận|occurrences?))?|t[ọo][aạ]\s+độ'
_MEDIA = r'(?:hình(?:\s+ảnh)?|ảnh)(?:\s+minh\s+họa)?'
_TEXT = r'thông\s+tin|văn\s+bản|text|chữ'
_VISUAL_ITEM = rf'{_MAP}|{_MEDIA}'
_ITEM = rf'(?:{_VISUAL_ITEM}|{_TEXT})'
_REQUEST = re.compile(
    r'(?:^|\bchỉ\s+)(?:(?P<only>chỉ)\s+)?'
    r'(?:(?:cần|muốn|lấy|cho(?:\s+xem)?|hi[ểệ]n\s+th[ịỉ]|xem|gửi|mở)\s+)?'
    rf'(?P<items>{_ITEM}(?:\s*(?:,|và|kèm)\s*(?:cả\s+)?{_ITEM})*)\b', re.I,
)
_NEGATED_DISPLAY = re.compile(
    r'\b(?:không\s+(?:cần|muốn)|(?:không|đừng|khỏi)\s+(?=hiện|hiển|cho|gửi|đính|mở|kèm)|bỏ\s+)'
    r'\s*(?:(?:hi[ểệ]n\s+th[ịỉ]|hiện|cho(?:\s+xem)?|gửi|đính\s+kèm|mở|kèm)\s+)?'
    rf'(?P<items>(?:{_VISUAL_ITEM})(?:\s*(?:,|và|hay|hoặc)\s*(?:cả\s+)?(?:{_VISUAL_ITEM}))*)',
    re.I,
)


def display_intent(question):
    """Return a retrieval question and explicit rendering flags."""
    suppressed = ' '.join(match['items'].casefold() for match in _NEGATED_DISPLAY.finditer(question))
    query = _NEGATED_DISPLAY.sub('', question).strip(' ,;?')
    request = _REQUEST.search(query)
    items = request['items'] if request else ''
    map_requested = bool(re.search(_MAP, items, re.I))
    media_requested = bool(re.search(_MEDIA, items, re.I))
    text_requested = bool(re.search(_TEXT, items, re.I))
    visual_request = map_requested or media_requested
    text_only = not visual_request and bool(_TEXT_ONLY.search(query))
    preferences = {
        'text_only': text_only,
        'show_map': not (text_only or re.search(_MAP, suppressed, re.I)) and (map_requested or not visual_request),
        'show_media': not (text_only or re.search(_MEDIA, suppressed, re.I)) and (media_requested or not visual_request),
    }
    if visual_request and not text_requested:
        preferences['show_text'] = False
    if visual_request:
        # Keep the subject and scope, replacing a display list with the scientific request.
        query = query[:request.start()] + ('thông tin ' if text_requested else '') + query[request.end():].lstrip()
    else:
        query = _TEXT_ONLY.sub('', query)
    query = re.sub(r'\s+(?:nhưng|và)\s*$', '', query.strip(' ,;?'), flags=re.I).strip(' ,;?')
    return query or question, preferences


def inherit_display(question, current, previous):
    """Follow the previous reply's restrictions for a follow-up on the same subject."""
    if not previous or current['text_only']:
        return current
    request = _REQUEST.search(_NEGATED_DISPLAY.sub('', question).strip())
    if request and re.search(_VISUAL_ITEM, request['items'], re.I):
        return {**current, 'text_only': False,
                'show_map': current['show_map'] and bool(re.search(_MAP, request['items'], re.I)),
                'show_media': current['show_media'] and bool(re.search(_MEDIA, request['items'], re.I))}
    if re.search(r'\b(?:đầy đủ|toàn diện|chi tiết)\b', question, re.I):
        return current
    return {**current, 'text_only':previous.get('text_only',False),
            'show_map':current['show_map'] and previous.get('show_map',True),
            'show_media':current['show_media'] and previous.get('show_media',True)}
