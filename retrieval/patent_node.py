from typing import Any, Dict, List, Optional


class PatentNode:
    def __init__(self, attrs: Optional[Dict[str, Any]] = None):
        attrs = attrs or {}
        self.pub_no: str = attrs.get("pub_no", "")
        self.app_no: str = attrs.get("app_no", "")
        self.title_cn: str = attrs.get("title_cn", "")
        self.title_en: str = attrs.get("title_en", "")
        self.abstract: str = attrs.get("abstract", "")
        self.independent_claims: List[str] = attrs.get("independent_claims", [])
        self.ipc_codes: List[str] = attrs.get("ipc_codes", [])
        self.cpc_codes: List[str] = attrs.get("cpc_codes", [])
        self.applicants: List[str] = attrs.get("applicants", [])
        self.inventors: List[str] = attrs.get("inventors", [])
        self.app_date: str = attrs.get("app_date", "")
        self.pub_date: str = attrs.get("pub_date", "")
        self.legal_status: str = attrs.get("legal_status", "")
        self.family_id: str = attrs.get("family_id", "")
        self.depth: int = attrs.get("depth", -1)
        self.source: str = attrs.get("source", "Root")
        self.select_score: float = attrs.get("select_score", 0.0)
        self.child: Dict[str, List["PatentNode"]] = {
            k: [PatentNode(c) for c in v]
            for k, v in attrs.get("child", {}).items()
        }
        self.extra: Dict[str, Any] = attrs.get("extra", {})

    @property
    def title(self) -> str:
        return self.title_cn or self.title_en or ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pub_no": self.pub_no,
            "app_no": self.app_no,
            "title_cn": self.title_cn,
            "title_en": self.title_en,
            "abstract": self.abstract,
            "independent_claims": self.independent_claims,
            "ipc_codes": self.ipc_codes,
            "cpc_codes": self.cpc_codes,
            "applicants": self.applicants,
            "inventors": self.inventors,
            "app_date": self.app_date,
            "pub_date": self.pub_date,
            "legal_status": self.legal_status,
            "family_id": self.family_id,
            "depth": self.depth,
            "source": self.source,
            "select_score": self.select_score,
            "child": {k: [c.to_dict() for c in v] for k, v in self.child.items()},
            "extra": self.extra,
        }

    @staticmethod
    def sort_key(node: "PatentNode") -> float:
        return node.select_score

    def flatten(self) -> List["PatentNode"]:
        result = [self]
        for children in self.child.values():
            for c in children:
                result.extend(c.flatten())
        return result
