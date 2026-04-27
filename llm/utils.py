import json
import re
from typing import Any, List, Optional


def extract_json_between_markers(text: str) -> Optional[Any]:
    patterns = [
        r"```json\s*(.*?)\s*```",
        r"```\s*(.*?)\s*```",
    ]
    for pattern in patterns:
        matches = re.findall(pattern, text, re.DOTALL)
        for m in matches:
            try:
                return json.loads(m)
            except json.JSONDecodeError:
                continue

    start = text.find("{")
    if start == -1:
        start = text.find("[")
    if start == -1:
        return None
    for end in range(len(text), start, -1):
        snippet = text[start:end]
        try:
            return json.loads(snippet)
        except json.JSONDecodeError:
            continue
    return None


def parse_tagged_list(text: str, tag: str) -> List[str]:
    pattern = rf"\[{tag}\](.*?)\[/{tag}\]"
    matches = re.findall(pattern, text, re.DOTALL)
    return [m.strip() for m in matches if m.strip()]
