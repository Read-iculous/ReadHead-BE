"""Public, IP-limited profile onboarding in User-ID development mode only."""

from fastapi import APIRouter

from app.schemas.profile import ProfileCreate
from app.schemas.responses import Envelope, UserResponse
from app.services.profile_service import create_profile

router = APIRouter(prefix="/profiles", tags=["Profile onboarding"])


@router.post("", status_code=201, response_model=Envelope[UserResponse])
async def create(data: ProfileCreate) -> dict:
    """Create a fresh profile; a repeated setup identifier returns the same one."""
    return await create_profile(data)
