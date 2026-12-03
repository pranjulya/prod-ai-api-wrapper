from fastapi import APIRouter, Request
from redis.exceptions import RedisError

from app.errors import RedisUnavailableError

router = APIRouter()


@router.get("/live")
async def live() -> dict[str, str]:
    return {"status": "live"}


@router.get("/ready")
async def ready(request: Request) -> dict[str, str]:
    try:
        await request.app.state.redis.ping()
    except RedisError:
        raise RedisUnavailableError() from None
    return {"status": "ready"}
