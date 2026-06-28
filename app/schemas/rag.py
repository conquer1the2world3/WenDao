from pydantic import BaseModel, Field
from typing import Any, Dict, List, Optional


class RAGQueryRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500, description="用户问题")
    top_k: int = Field(5, ge=1, le=20, description="检索数量")
    score_threshold: float = Field(0.55, ge=0.0, le=1.0, description="最低相似度阈值，低于此值的结果将被过滤")


class RAGSource(BaseModel):
    history_id: str = Field("", description="来源历史记录ID")
    source: str = Field("", description="来源名称")
    created_at: str = Field("", description="推送时间")
    ai_summary: str = Field("", description="AI摘要片段")
    score: float = Field(0.0, description="相似度分数")


class RAGQueryResponse(BaseModel):
    answer: str = Field("", description="RAG生成的回答")
    sources: List[RAGSource] = Field(default_factory=list, description="参考来源")
    tokens_used: int = Field(0, description="生成消耗tokens")
