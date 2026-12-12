from typing import Literal


ContentRating = Literal["ALL_AGES", "13_PLUS", "18_PLUS", "UNKNOWN"]
ContentTag = Literal[
    "nudity",
    "sexual_content",
    "explicit_sexual_content",
    "violence",
    "graphic_violence",
    "profanity",
    "hate_speech",
    "harassment",
    "gambling",
    "drug_use",
    "alcohol",
    "tobacco",
    "weapons",
    "self_harm",
    "dangerous_activity",
    "terrorism",
    "financial_risk",
    "scam_or_fraud",
]

CONTENT_TAGS: tuple[ContentTag, ...] = (
    "nudity",
    "sexual_content",
    "explicit_sexual_content",
    "violence",
    "graphic_violence",
    "profanity",
    "hate_speech",
    "harassment",
    "gambling",
    "drug_use",
    "alcohol",
    "tobacco",
    "weapons",
    "self_harm",
    "dangerous_activity",
    "terrorism",
    "financial_risk",
    "scam_or_fraud",
)
