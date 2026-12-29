"""Registry of transactional email provider adapters (optional Gmail SMTP + 6 API providers)."""

from __future__ import annotations

from typing import Dict, List

from .base import EmailPayload, EmailProviderAdapter, ProviderSendResult
from .brevo import BrevoProvider
from .gmail_smtp import GmailSMTPProvider
from .mailgun import MailgunProvider
from .mailjet import MailjetProvider
from .mailtrap import MailtrapProvider
from .resend import ResendProvider
from .sendpulse import SendPulseProvider


def build_default_providers() -> List[EmailProviderAdapter]:
    """Return all provider adapters in default failover priority order."""
    return [
        GmailSMTPProvider(),
        BrevoProvider(),
        SendPulseProvider(),
        MailjetProvider(),
        ResendProvider(),
        MailtrapProvider(),
        MailgunProvider(),
    ]


def build_provider_map() -> Dict[str, EmailProviderAdapter]:
    return {provider.key: provider for provider in build_default_providers()}


__all__ = [
    "EmailPayload",
    "EmailProviderAdapter",
    "ProviderSendResult",
    "GmailSMTPProvider",
    "BrevoProvider",
    "SendPulseProvider",
    "MailjetProvider",
    "ResendProvider",
    "MailtrapProvider",
    "MailgunProvider",
    "build_default_providers",
    "build_provider_map",
]
