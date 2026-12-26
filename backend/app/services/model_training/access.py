"""The preview is independent of the existing instruction training mode."""
from fastapi import HTTPException

from app.ee import license


def enabled(settings):
    if not settings or not license.has_feature("model_training"):
        return False
    flag = settings.get_config("model_training")
    return (flag.get("value") if isinstance(flag, dict) else getattr(flag, "value", flag)) is True


def require(org):
    if not license.has_feature("model_training"):
        raise HTTPException(402, "Model training requires the enterprise model training feature")
    if not enabled(org.settings):
        raise HTTPException(403, "Enable the model training preview in AI settings")


def training_grants(settings):
    """Model grants can open training chat only while the preview is available."""
    if enabled(settings):
        return ("manage_instructions", "train_models", "manage_models")
    return ("manage_instructions",)
