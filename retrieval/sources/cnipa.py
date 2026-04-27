from typing import Dict, List, Optional

from retrieval.sources.base import PatentSourceBase


class CNIPASource(PatentSourceBase):
    name = "cnipa"

    def __init__(self):
        raise NotImplementedError(
            "CNIPA 数据源待接入。建议参考 https://pss-system.cnipa.gov.cn/ 公开 API 或第三方代理。"
        )

    def search(self, query, num=10, end_date=None, country="CN"):
        raise NotImplementedError

    def get_patent(self, pub_no):
        raise NotImplementedError

    def get_citations(self, pub_no):
        raise NotImplementedError
