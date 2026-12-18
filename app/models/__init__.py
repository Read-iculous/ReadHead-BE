"""Register the complete application metadata and export ORM entities."""

from app.models.admin_audit import AdminAuditLog
from app.models.api_key import UserApiKey
from app.models.auth_session import AuthSession
from app.models.conversation import Conversation, Message
from app.models.email_token import EmailVerificationToken, PasswordResetToken
from app.models.feedback import AiFeedback
from app.models.highlight import Highlight
from app.models.quiz import QuizRecord
from app.models.reading_history import ReadingHistory
from app.models.refresh_token import RefreshToken
from app.models.system_feedback import SystemFeedback
from app.models.usage import UsageDaily
from app.models.user import OAuthAccount, User
from app.models.user_setting import UserSetting

__all__ = [
    "AdminAuditLog",
    "UserApiKey",
    "AuthSession",
    "Conversation",
    "Message",
    "EmailVerificationToken",
    "PasswordResetToken",
    "AiFeedback",
    "Highlight",
    "QuizRecord",
    "ReadingHistory",
    "RefreshToken",
    "SystemFeedback",
    "UsageDaily",
    "User",
    "OAuthAccount",
    "UserSetting",
]
