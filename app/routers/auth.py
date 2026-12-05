"""Legacy auth endpoints; router registration is disabled in User-ID mode."""

from fastapi import APIRouter, Depends, Request, Response

from app.core.auth import Principal, get_current_user, get_optional_user
from app.schemas.auth import (
    ForgotPasswordRequest,
    GitHubAuthRequest,
    GoogleAuthRequest,
    ResetPasswordRequest,
    TokenRefreshRequest,
    UserLoginRequest,
    UserRegisterRequest,
    VerifyEmailRequest,
    VerifyEmailResendRequest,
)
from app.schemas.responses import (
    Envelope,
    TokenResponse,
    UserWithVerificationResponse,
)
from app.services import auth_service

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post(
    "/register",
    status_code=201,
    response_model=Envelope[UserWithVerificationResponse],
    response_model_exclude_none=False,
)
async def register(data: UserRegisterRequest) -> dict:
    """Register an account with default settings."""
    return await auth_service.register(data)


@router.post(
    "/login", response_model=Envelope[TokenResponse], response_model_exclude_none=False
)
async def login(data: UserLoginRequest, request: Request) -> dict:
    """Issue a revocable session token pair."""
    return await auth_service.login(data, request.headers.get("user-agent"))


@router.post(
    "/oauth/google",
    response_model=Envelope[TokenResponse],
    response_model_exclude_none=False,
)
async def google(data: GoogleAuthRequest, request: Request) -> dict:
    """Verify a Google ID token and link a verified account."""
    return await auth_service.oauth(
        "google", data.id_token.get_secret_value(), request.headers.get("user-agent")
    )


@router.post(
    "/oauth/github",
    response_model=Envelope[TokenResponse],
    response_model_exclude_none=False,
)
async def github(data: GitHubAuthRequest, request: Request) -> dict:
    """Exchange a GitHub code and require a verified primary email."""
    return await auth_service.oauth(
        "github", data.code.get_secret_value(), request.headers.get("user-agent")
    )


@router.post(
    "/refresh",
    response_model=Envelope[TokenResponse],
    response_model_exclude_none=False,
)
async def refresh(data: TokenRefreshRequest) -> dict:
    """Rotate within the existing auth session."""
    return await auth_service.refresh(data.refresh_token.get_secret_value())


@router.post("/logout", status_code=204)
async def logout(
    data: TokenRefreshRequest, current: Principal = Depends(get_current_user)
) -> Response:
    """Revoke this session's entire refresh-token chain."""
    await auth_service.logout(current, data.refresh_token.get_secret_value())
    return Response(status_code=204)


@router.post(
    "/verify-email/resend",
    response_model=Envelope[None],
    response_model_exclude_none=False,
)
async def resend_verification(
    data: VerifyEmailResendRequest,
    current: Principal | None = Depends(get_optional_user),
) -> dict:
    """Re-send the verification email; auth optional, per-address capped."""
    if data.email is None:
        if current is None:
            # Body-less anonymous calls stay neutral without any lookup.
            return {
                "data": None,
                "message": (
                    "If that address can be verified, a new email has been sent."
                ),
            }
        data.email = (await auth_service.email_for_principal(current)) or ""
    return await auth_service.resend_verification(data)


@router.post(
    "/verify-email",
    response_model=Envelope[dict],
    response_model_exclude_none=False,
)
async def verify_email(data: VerifyEmailRequest) -> dict:
    """Consume the emailed verification token (single use, TTL-bound)."""
    return await auth_service.verify_email(data)


@router.post(
    "/forgot-password",
    response_model=Envelope[None],
    response_model_exclude_none=False,
)
async def forgot_password(data: ForgotPasswordRequest) -> dict:
    """Always answer neutrally under the shared per-address budget."""
    return await auth_service.forgot_password(data)


@router.post(
    "/reset-password",
    response_model=Envelope[None],
    response_model_exclude_none=False,
)
async def reset_password(data: ResetPasswordRequest) -> dict:
    """Set the new password and revoke every session of the account."""
    return await auth_service.reset_password(data)
