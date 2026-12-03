"""Translate supported layout requests into exact Unreal reflection queries."""

import re

from mcps.ue_pie_regression.oracle import package_path


_OPERATIONS = {
    "SetWorldScale3D": ("SceneComponent", ("设置世界缩放", "设世界缩放", "设置世界空间缩放")),
    "SetRelativeScale3D": ("SceneComponent", ("设置相对缩放", "设相对缩放")),
    "SetVectorParameterValue": ("MaterialInstanceDynamic", ("设置向量参数", "设置颜色参数", "设置材质向量参数")),
    "SetScalarParameterValue": ("MaterialInstanceDynamic", ("设置标量参数", "设置材质标量参数")),
    "SetMaterial": ("PrimitiveComponent", ("设置材质",)),
}
_COMPONENTS = {"球体": "Sphere", "球体组件": "Sphere", "天空盒": "Skybox", "天空球": "SkySphere"}
_GRAPHS = {"构造脚本": "UserConstructionScript", "构造图": "UserConstructionScript",
           "事件图": "EventGraph", "EventGraph": "EventGraph", "UserConstructionScript": "UserConstructionScript"}
_ACTION = re.compile(r"^(?:(?:请|麻烦|帮我)\s*)*(?:(?:找出|找到|定位|整理|查找|把|在)\s*){0,2}")
_TAIL = re.compile(
    r"\s*(?:的?(?:这|那)?一?段(?:节点|蓝图)?|"
    r"的(?:那组|这组)?节点(?:和(?:它的)?(?:两个|两条|两路)输入)?)?\s*"
    r"(?:排整齐|排列整齐|整理好|整理一下)?[。.!！]?\s*$"
)
_QUOTES = {'「': '」', '“': '”', '"': '"', "'": "'", '`': '`', '『': '』'}
_OPEN = re.escape("".join(_QUOTES))
_CLOSE = re.escape("".join(_QUOTES.values()))
_PARAMETER = re.compile(rf"设置\s*名为\s*([{_OPEN}])([^{_OPEN}{_CLOSE}\r\n]+)([{_CLOSE}])"
                        r"\s*的\s*(?:材质)?(标量|颜色|向量)参数$")


def _component_filter(text):
    text = re.sub(r"^(?:给|为|对)\s*", "", text.strip())
    text = text.removesuffix("的").strip()
    if text in _COMPONENTS:
        return {"component": _COMPONENTS[text]}
    if len(text) >= 2 and text[0] in _QUOTES and text[-1] == _QUOTES[text[0]]:
        name = text[1:-1].strip()
        if name and all(c.isalnum() or c in "_ " for c in name):
            return {"component": name, "component_exact": True}
    if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", text):
        return {"component": text, "component_exact": True}
    raise ValueError("Unsupported component description. Use a component name or an alias such as 球体.")


def parse_selection_request(request, *, blueprint):
    """Parse one positive request. Reject leftover qualifiers instead of guessing."""
    if not isinstance(request, str) or not request.strip():
        raise ValueError("A nonempty selection_request is required")
    text = _ACTION.sub("", request.strip(), count=1).strip()
    package = package_path(blueprint)
    leaf = package.rsplit("/", 1)[-1]
    scope = re.match(
        rf"^(?:蓝图\s*)?(?:{re.escape(package + '.' + leaf)}|{re.escape(package)}|{re.escape(leaf)})"
        r"\s*(?:蓝图)?\s*(?:里面|中的|里的|中|里|的|(?=构造脚本|构造图|事件图))\s*[，,]?\s*", text, re.I)
    if scope:
        text = text[scope.end():]
    filters = {}
    for display, graph in _GRAPHS.items():
        part = re.match(re.escape(display) + r"\s*(?:里面|中的|里的|中|里|的)\s*[，,]?\s*", text, re.I)
        if part:
            filters["graph"] = graph
            text = text[part.end():]
            break
    text = _TAIL.sub("", text, count=1).strip()
    possessive = re.fullmatch(r"(?:设置|设定)\s*(.+?)\s*的\s*(世界缩放|相对缩放)", text)
    if possessive:
        filters.update(_component_filter(possessive[1]))
        text = "设置" + possessive[2]
    parameter = _PARAMETER.search(text)
    if parameter:
        if _QUOTES[parameter[1]] != parameter[3] or not parameter[2].strip():
            raise ValueError("Expected one quoted parameter name")
        filters["parameter"] = parameter[2].strip()
        text = text[:parameter.start()] + "设置" + parameter[4] + "参数"
    for function, (owner, phrases) in _OPERATIONS.items():
        for phrase in (*phrases, function):
            if text.casefold().endswith(phrase.casefold()):
                head = text[:-len(phrase)]
                if phrase == function and re.search(r"[A-Za-z0-9_]$", head):
                    continue
                prefix = head.strip()
                if prefix:
                    filters.update(_component_filter(prefix))
                return {**filters, "function": function, "function_owner": "/Script/Engine." + owner}
    raise ValueError("Unsupported layout request. Specify a world or relative scale, material, or material parameter setter.")
