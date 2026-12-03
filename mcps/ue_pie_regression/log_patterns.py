"""Blueprint diagnostics emitted by Unreal during compilation and playback."""

import re


BP_ERROR = re.compile(
    r"\b(?:LogBlueprint(?:Compiler)?|LogK2Compiler|LogScript(?:Core)?)"
    r":\s*(?:Error|Fatal):|\bBlueprint Runtime Error:|"
    r"\bLogScript(?:Core)?:\s*Warning:\s*(?:Accessed None|Attempted to access \S+ via property)",
    re.I,
)
