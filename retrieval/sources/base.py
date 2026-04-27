from abc import ABC, abstractmethod
from typing import Dict, List, Optional


class PatentSourceBase(ABC):
    name: str = "base"

    @abstractmethod
    def search(
        self,
        query: str,
        num: int = 10,
        end_date: Optional[str] = None,
        country: str = "CN",
    ) -> List[str]:
        """检索专利，返回公开号列表（如 ["CN108888888A", ...]）"""
        ...

    @abstractmethod
    def get_patent(self, pub_no: str) -> Optional[Dict]:
        """获取专利详情。返回 dict，字段对齐 PatentNode：
        pub_no, app_no, title_cn, title_en, abstract, independent_claims,
        ipc_codes, cpc_codes, applicants, inventors, app_date, pub_date,
        legal_status, family_id
        """
        ...

    @abstractmethod
    def get_citations(self, pub_no: str) -> Dict[str, List[str]]:
        """获取专利引证关系。返回：
        {
            "cites": ["公开号1", ...],       # 本专利引用的现有专利
            "cited_by": ["公开号1", ...],    # 引用本专利的后续专利
            "family": ["公开号1", ...],      # 同族专利
        }
        """
        ...
