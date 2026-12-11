"""AI 调用留痕与结果缓存（ai_generations 表，UNIQUE(scene,prompt_version,input_hash)）。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import now_iso
from app.models.entities import AiGeneration


def find_cached(
    db: Session, *, scene: str, prompt_version: str, input_hash: str
) -> AiGeneration | None:
    return db.scalar(
        select(AiGeneration).where(
            AiGeneration.scene == scene,
            AiGeneration.prompt_version == prompt_version,
            AiGeneration.input_hash == input_hash,
            AiGeneration.status == "success",
        )
    )


def record(
    db: Session,
    *,
    scene: str,
    prompt_version: str,
    input_hash: str,
    model: str,
    status: str,
    result_text: str | None = None,
    error_code: str | None = None,
    user_id: int | None = None,
    request_tokens: int | None = None,
    response_tokens: int | None = None,
    latency_ms: int | None = None,
) -> AiGeneration:
    row = db.scalar(
        select(AiGeneration).where(
            AiGeneration.scene == scene,
            AiGeneration.prompt_version == prompt_version,
            AiGeneration.input_hash == input_hash,
        )
    )
    if row is None:
        row = AiGeneration(
            user_id=user_id,
            scene=scene,
            input_hash=input_hash,
            prompt_version=prompt_version,
            model=model,
            status=status,
            result_text=result_text,
            error_code=error_code,
            request_tokens=request_tokens,
            response_tokens=response_tokens,
            latency_ms=latency_ms,
            created_at=now_iso(),
        )
        db.add(row)
    else:
        row.status = status
        row.result_text = result_text
        row.error_code = error_code
        row.user_id = user_id or row.user_id
        row.request_tokens = request_tokens
        row.response_tokens = response_tokens
        row.latency_ms = latency_ms
    db.flush()
    return row