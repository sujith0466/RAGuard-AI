"""Retrieval Pipeline provider configuration settings."""

from pydantic import Field
from pydantic_settings import BaseSettings


class RetrievalSettings(BaseSettings):
    """Configuration for retrieval providers and reranking models."""

    reranker_model: str = Field(
        default="BAAI/bge-reranker-large", alias="RERANKER_MODEL"
    )
    rerank_candidate_cap: int = Field(
        default=30, ge=1, le=100, alias="RERANK_CANDIDATE_CAP"
    )

    model_config = {
        "populate_by_name": True,
        "env_file": (".env", ".env.local"),
        "extra": "ignore",
    }
