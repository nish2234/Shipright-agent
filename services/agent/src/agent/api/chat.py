from typing import Annotated

from fastapi import APIRouter, Depends

from .. import pipeline
from .schemas import ChatRequest, ChatResponse

router = APIRouter(prefix="/v1", tags=["chat"])


@router.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, deps: Annotated[pipeline.PipelineDeps, Depends(pipeline.get_deps)]):
    """Runs the full pipeline synchronously. The server stores no conversation session."""
    return await pipeline.run_chat(req, deps)
