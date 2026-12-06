from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """Custom user model — extend this as your project requires."""

    can_use_mail_merge = models.BooleanField(
        default=False,
        help_text="Allow this user to access the Mail Merge feature.",
    )

    class Meta:
        verbose_name = "User"
        verbose_name_plural = "Users"

    def __str__(self):
        return self.email or self.username


class ShortLink(models.Model):
    """A Zipline short link created from Ember, with the last view count we saw."""

    zipline_id = models.CharField(max_length=64, unique=True)
    code = models.CharField(max_length=64)
    vanity = models.CharField(max_length=64, blank=True)
    destination = models.URLField(max_length=2000)
    short_url = models.URLField(max_length=500)
    note = models.CharField(max_length=200, blank=True)
    views = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(
        "core.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="short_links",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.public_url

    @property
    def public_url(self) -> str:
        from .zipline import public_short_url

        return public_short_url(self.short_url)


class AskEmberConversation(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    chat_id = models.CharField(max_length=64, blank=True)
    messages = models.JSONField(default=list)
    pending_id = models.CharField(max_length=64, blank=True)
    pending_since = models.DateTimeField(null=True)

    def __str__(self):
        return f"Ask Ember conversation for user {self.user_id}"
