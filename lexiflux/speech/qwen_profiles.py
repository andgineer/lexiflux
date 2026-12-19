from dataclasses import dataclass

from lexiflux.speech.languages import LearningLanguage


@dataclass(frozen=True)
class VoiceProfile:
    codec: str
    speaker: str
    delivery: str


PROFILES: dict[LearningLanguage, VoiceProfile] = {
    "en": VoiceProfile(
        "english",
        "Aiden",
        "Natural connected American English at casual conversation speed.",
    ),
    "de": VoiceProfile(
        "german",
        "Aiden",
        "Natürliche, idiomatische Aussprache auf Hochdeutsch in ruhigem Gesprächstempo.",
    ),
    "es": VoiceProfile(
        "spanish",
        "Aiden",
        "Natural connected Spanish at casual conversation speed.",
    ),
    "fr": VoiceProfile("french", "Aiden", "Natural connected French at casual conversation speed."),
    "it": VoiceProfile(
        "italian",
        "Aiden",
        "Natural connected Italian at casual conversation speed.",
    ),
    "ko": VoiceProfile("korean", "Sohee", "Natural connected Korean at casual conversation speed."),
    "pt": VoiceProfile(
        "portuguese",
        "Aiden",
        "Natural connected Portuguese at casual conversation speed.",
    ),
    "ru": VoiceProfile(
        "russian",
        "Aiden",
        "Natural connected Russian at casual conversation speed.",
    ),
    "zh-CN": VoiceProfile(
        "chinese",
        "Vivian",
        "Natural connected Mandarin Chinese at casual conversation speed.",
    ),
}


def delivery_instruction(text: str, language: LearningLanguage = "en") -> str:
    delivery = PROFILES[language].delivery
    start = text.lstrip().lower().replace("’", "'")
    if language == "en" and start.startswith(("i don't think", "i'm concerned", "i'm worried")):
        return f"{delivery} Flag a realistic concern to a colleague in a calm, tactful way."
    if text.rstrip().endswith("?"):
        if language == "de":
            return f"{delivery} Frage freundlich und zusammenhängend."
        return f"{delivery} Ask the question with genuine interest in one smooth turn."
    return delivery
