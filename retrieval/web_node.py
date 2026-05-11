from typing import Any, Dict, Optional


class WebNode:
    def __init__(self, attrs: Optional[Dict[str, Any]] = None):
        attrs = attrs or {}
        self.url: str = attrs.get("url", "")
        self.title: str = attrs.get("title", "")
        self.snippet: str = attrs.get("snippet", "")
        self.domain: str = attrs.get("domain", "")
        self.pub_date: str = attrs.get("pub_date", "")
        self.source: str = attrs.get("source", "Web")
        self.select_score: float = float(attrs.get("select_score", 0.0))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "snippet": self.snippet,
            "domain": self.domain,
            "pub_date": self.pub_date,
            "source": self.source,
            "select_score": self.select_score,
        }

    @staticmethod
    def sort_key(node: "WebNode") -> float:
        return node.select_score
