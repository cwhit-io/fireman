from django.conf import settings
from django.db import models
from django.urls import reverse


class Estimate(models.Model):
    """A saved in-house print quote. Lines are priced again from current rates."""

    title = models.CharField(max_length=200)
    notes = models.TextField(blank=True)
    ministry = models.CharField(max_length=200, blank=True)
    gl_number = models.CharField(max_length=50, blank=True)
    account_name = models.CharField(max_length=200, blank=True)
    lines = models.JSONField(default=list)
    result = models.JSONField(default=dict, blank=True)
    total = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    per_piece = models.DecimalField(
        max_digits=12, decimal_places=3, null=True, blank=True
    )
    paper_unknown = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="print_estimates",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = "Estimate"
        verbose_name_plural = "Estimates"

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("estimates:edit", args=[self.pk])
