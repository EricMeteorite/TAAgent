"""Parse supported Chinese descriptions of existing level graph execution paths."""

import re


_LIGHT = r"(?:方向光|定向光)"
_OPERATIONS = (
    (rf"调整\s*{_LIGHT}", "adjust_light", True),
    (rf"(?:旋转\s*{_LIGHT}|(?:设置|调整)\s*{_LIGHT}\s*的\s*(?:世界)?旋转"
     rf"|(?:给|为)\s*{_LIGHT}\s*设置\s*(?:世界)?旋转)", "set_world_rotation", True),
    (r"(?:设置\s*(?:世界)?旋转|(?:K2_)?SetWorldRotation)", "set_world_rotation", False),
)
_LEAD = re.compile(r"^(?:(?:请|麻烦|帮我)\s*)*(?:把|找出|找到|定位|查找|整理)?\s*"
                   r"(?:关卡蓝图\s*(?:里|中|的)\s*)?")
_TAIL = re.compile(r"(?:的?\s*(?:(?:那|这)?一?段(?:节点|蓝图)?|(?:那组|这组)?节点))?\s*"
                   r"(?:排整齐|排列整齐|整理好|整理一下)?\s*[。.!！]?\s*$")
_COUNT = r"(?:[1-9][0-9]*|[一二三四五六七八九十])"
_ORDINAL = rf"(?:首次|第\s*{_COUNT}\s*次)"
_ORDINAL_START = re.compile(rf"^({_ORDINAL})\s*")
_ORDINAL_END = re.compile(rf"\s*({_ORDINAL})\s*触发(?:时|后)?$")
_BRANCH = re.compile(rf"(?:走|经|经过|通过|沿)?\s*(?:MultiGate\s*(?:的)?\s*)?"
                     rf"(?:Out\s*(0|[1-9][0-9]*)\s*(?:分支)?|第\s*({_COUNT})\s*(?:路|个分支|条分支)|首路)"
                     rf"\s*(?:的)?$", re.I)
_KEY = r"(?:空格|spacebar|space|回车|enter|[A-Z0-9])"
_TRIGGER = re.compile(rf"(?:(按下|按|松开|释放)\s*({_KEY})(?:\s*键)?"
                      rf"|({_KEY})(?:\s*键)?\s*(按下|松开|释放))\s*(?:时|后)?", re.I | re.ASCII)
_DIGITS = ("Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine")


def _count(token):
    token = token.strip()
    return int(token) if token.isascii() else "一二三四五六七八九十".index(token) + 1


def _ordinal(token):
    return 1 if token == "首次" else _count(token[1:-1])


def _key(name):
    name = name.casefold()
    if name in ("空格", "space", "spacebar"):
        return "SpaceBar"
    if name in ("回车", "enter"):
        return "Enter"
    return _DIGITS[int(name)] if name.isdigit() else name.upper()


def parse_level_request(request):
    """Return only the supplied constraints. An activation ordinal is one-based.

    An explicit branch index refers to a physical zero-based MultiGate output.
    The graph reader must prove the activation order from the actual gate wiring.
    """
    if not isinstance(request, str) or not request.strip():
        raise ValueError("请提供关卡蓝图定位描述")
    text = _LEAD.sub("", request.strip(), count=1)
    text = _TAIL.sub("", text, count=1).strip()
    for pattern, operation, directional in _OPERATIONS:
        match = re.search(r"(?:" + pattern + r")$", text, re.I)
        if match:
            break
    else:
        raise ValueError("无法完整识别关卡操作，可指定调整方向光或设置世界旋转")
    filters = {"operation": operation}
    if directional:
        filters["target_class"] = "/Script/Engine.DirectionalLight"
    prefix = text[:match.start()].strip().removesuffix("，").strip()
    if branch := _BRANCH.search(prefix):
        out, numbered = branch.groups()
        filters["branch_index"] = int(out) if out is not None else _count(numbered or "一") - 1
        prefix = prefix[:branch.start()].strip().removesuffix("，").strip()
    if not prefix:
        return filters
    if first := _ORDINAL_START.match(prefix):
        filters["ordinal"] = _ordinal(first[1])
        prefix = prefix[first.end():]
    elif last := _ORDINAL_END.search(prefix):
        filters["ordinal"] = _ordinal(last[1])
        prefix = prefix[:last.start()].strip()
    trigger = _TRIGGER.fullmatch(prefix)
    if not trigger:
        raise ValueError("无法完整识别关卡触发条件，可指定第一次按空格、松开 W 键或 MultiGate 的 Out 0")
    before, key_after, key_before, after = trigger.groups()
    filters["key"] = _key(key_after or key_before)
    filters["event"] = "Released" if (before or after) in ("松开", "释放") else "Pressed"
    return filters
