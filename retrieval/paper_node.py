from typing import Any, Dict, List, Optional


class PaperNode:
    def __init__(self, attrs: Optional[Dict[str, Any]] = None):
        attrs = attrs or {}
        self.arxiv_id: str = attrs.get("arxiv_id", "")
        self.title: str = attrs.get("title", "")
        self.abstract: str = attrs.get("abstract", "")
        self.method_text: str = attrs.get("method_text", "")
        self.authors: List[str] = attrs.get("authors", [])
        self.pub_date: str = attrs.get("pub_date", "")
        self.source: str = attrs.get("source", "Arxiv")
        self.select_score: float = float(attrs.get("select_score", 0.0))
        self.depth: int = int(attrs.get("depth", 0))
        self.parent_id: str = attrs.get("parent_id", "")
        self.expanded_sections: List[str] = attrs.get("expanded_sections", [])

    def to_dict(self) -> Dict[str, Any]:
        return {
            "arxiv_id": self.arxiv_id,
            "title": self.title,
            "abstract": self.abstract,
            "method_text": self.method_text,
            "authors": self.authors,
            "pub_date": self.pub_date,
            "source": self.source,
            "select_score": self.select_score,
            "depth": self.depth,
            "parent_id": self.parent_id,
            "expanded_sections": self.expanded_sections,
        }

    @staticmethod
    def sort_key(node: "PaperNode") -> float:
        return node.select_score
