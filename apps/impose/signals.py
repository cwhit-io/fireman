import logging
from copy import copy

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.db.models.signals import pre_save
from django.dispatch import receiver

from .models import Size

logger = logging.getLogger(__name__)


def _format_validation_error(exc: ValidationError) -> str:
    if hasattr(exc, "message_dict"):
        return "; ".join(
            f"{field}: {' '.join(messages)}"
            for field, messages in exc.message_dict.items()
        )
    return "; ".join(exc.messages) or str(exc)


def validate_linked_geometry_for_size(size: Size) -> None:
    """Raise ValidationError if resizing *size* invalidates a linked profile."""
    if size.pk is None:
        return
    previous = Size.objects.only("width", "height").filter(pk=size.pk).first()
    if previous is None:
        return
    if previous.width == size.width and previous.height == size.height:
        return

    from apps.cutter.models import CutterProfile

    profiles = CutterProfile.objects.select_related("sheet_size", "cut_size").filter(
        Q(sheet_size_id=size.pk) | Q(cut_size_id=size.pk)
    )
    invalid = []
    for profile in profiles:
        candidate = copy(profile)
        candidate._state = copy(profile._state)
        candidate._state.fields_cache = dict(profile._state.fields_cache)
        if profile.sheet_size_id == size.pk:
            candidate.sheet_size = size
        if profile.cut_size_id == size.pk:
            candidate.cut_size = size
        try:
            candidate.full_clean()
        except ValidationError as exc:
            invalid.append(f"'{profile.name}' ({_format_validation_error(exc)})")
    if invalid:
        raise ValidationError(
            f"Cannot resize Size '{size.name}' because it would make linked "
            f"cutter profile(s) invalid: {'; '.join(invalid)}"
        )


@receiver(pre_save, sender=Size)
def validate_geometry_links_on_size_save(sender, instance, **kwargs):
    """Refuse Size changes that would leave linked cutter profiles grid-invalid."""
    update_fields = kwargs.get("update_fields")
    if update_fields is not None and not ({"width", "height"} & set(update_fields)):
        return
    validate_linked_geometry_for_size(instance)
