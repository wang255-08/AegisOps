"""Read-only setup status and per-admin welcome-guide preference."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from aegisops.auth.context import AuthUser
from aegisops.config.config import Config
from aegisops.provider.credential import get_api_key
from aegisops.server.auth import require_admin
from aegisops.server.routes.provider import _get_inline_provider_api_key
from aegisops.storage.storage import Storage

router = APIRouter()


class OnboardingStatus(BaseModel):
    completed: bool
    dismissed: bool


class OnboardingDismissal(BaseModel):
    dismissed: bool


def _preference_key(user: AuthUser) -> list[str]:
    # Reuse the legacy key so an upgrade respects an administrator's prior dismissal.
    return ["onboarding", "draft", user.id]


@router.get("/status", response_model=OnboardingStatus)
async def get_onboarding_status(user: AuthUser = Depends(require_admin)) -> OnboardingStatus:
    stored = await Storage.read(_preference_key(user))
    dismissed = isinstance(stored, dict) and stored.get("dismissed") is True
    default_model = await Config.resolve_default_llm()
    provider_id = default_model and default_model.get("provider_id")
    completed = bool(provider_id and (get_api_key(provider_id) or _get_inline_provider_api_key(provider_id)))
    return OnboardingStatus(completed=completed, dismissed=dismissed)


@router.post("/dismiss", response_model=OnboardingDismissal)
async def dismiss_onboarding(user: AuthUser = Depends(require_admin)) -> OnboardingDismissal:
    # Former wizard drafts are no longer used; this writes only a UI preference.
    await Storage.write(_preference_key(user), {"dismissed": True})
    return OnboardingDismissal(dismissed=True)
