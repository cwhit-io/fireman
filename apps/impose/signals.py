from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import ImpositionTemplate, PrintSize


@receiver(post_save, sender=PrintSize)
def sync_template_scalars_from_print_size(sender, instance, **kwargs):
    """Keep template scalar geometry in step when a linked PrintSize changes."""
    ImpositionTemplate.objects.filter(cut_size=instance).update(
        cut_width=instance.width,
        cut_height=instance.height,
    )
    ImpositionTemplate.objects.filter(sheet_size=instance).update(
        sheet_width=instance.width,
        sheet_height=instance.height,
    )
