import logging
from copy import copy

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from .models import ImpositionTemplate, PrintSize

logger = logging.getLogger(__name__)


def _linked_templates(size: PrintSize):
    if size.pk is None:
        return ImpositionTemplate.objects.none()
    return ImpositionTemplate.objects.filter(
        Q(cut_size_id=size.pk) | Q(sheet_size_id=size.pk)
    ).select_related("cut_size", "sheet_size")


def _format_validation_error(exc: ValidationError) -> str:
    if hasattr(exc, "message_dict"):
        return "; ".join(
            f"{field}: {' '.join(messages)}"
            for field, messages in exc.message_dict.items()
        )
    return "; ".join(exc.messages) or str(exc)


def _candidate_template(template: ImpositionTemplate, size: PrintSize):
    """Copy *template* with the pending PrintSize dimensions applied in memory."""
    candidate = copy(template)
    candidate._state = copy(template._state)
    candidate._state.fields_cache = dict(template._state.fields_cache)
    if template.cut_size_id == size.pk:
        candidate.cut_size = size
        candidate.cut_width = size.width
        candidate.cut_height = size.height
    if template.sheet_size_id == size.pk:
        candidate.sheet_size = size
        candidate.sheet_width = size.width
        candidate.sheet_height = size.height
    return candidate


def validate_linked_templates_for_size(size: PrintSize) -> None:
    """Raise ValidationError if resizing *size* would invalidate a linked template."""
    if size.pk is None:
        return
    previous = PrintSize.objects.only("width", "height").filter(pk=size.pk).first()
    if previous is None:
        return
    if previous.width == size.width and previous.height == size.height:
        return

    invalid = []
    for template in _linked_templates(size):
        candidate = _candidate_template(template, size)
        try:
            candidate.full_clean()
        except ValidationError as exc:
            invalid.append(f"'{template.name}' ({_format_validation_error(exc)})")
    if invalid:
        raise ValidationError(
            f"Cannot resize PrintSize '{size.name}' because it would make linked "
            f"imposition template(s) invalid: {'; '.join(invalid)}"
        )


@receiver(pre_save, sender=PrintSize)
def validate_template_fit_on_size_save(sender, instance, **kwargs):
    """Refuse PrintSize changes that would leave linked templates grid-invalid."""
    update_fields = kwargs.get("update_fields")
    if update_fields is not None and not ({"width", "height"} & set(update_fields)):
        return
    validate_linked_templates_for_size(instance)


@receiver(post_save, sender=PrintSize)
def sync_template_scalars_from_print_size(sender, instance, **kwargs):
    """Keep template scalar geometry and updated_at in step when a PrintSize changes."""
    update_fields = kwargs.get("update_fields")
    if update_fields is not None and not ({"width", "height"} & set(update_fields)):
        return
    for template in _linked_templates(instance):
        changes = {}
        if template.cut_size_id == instance.pk:
            template.cut_width = instance.width
            template.cut_height = instance.height
            changes.update(cut_width=instance.width, cut_height=instance.height)
        if template.sheet_size_id == instance.pk:
            template.sheet_width = instance.width
            template.sheet_height = instance.height
            changes.update(sheet_width=instance.width, sheet_height=instance.height)
        if not changes:
            continue
        try:
            template.full_clean()
        except ValidationError as exc:
            logger.warning(
                "Not syncing geometry for template %s (%s) after PrintSize %s "
                "changed: %s",
                template.pk,
                template.name,
                instance.pk,
                _format_validation_error(exc),
            )
            continue
        template.save(update_fields=[*changes, "updated_at"])
