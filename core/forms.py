import re

from django import forms

_VANITY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_INPUT = {"class": "input input-bordered w-full"}


class ShortLinkForm(forms.Form):
    destination = forms.URLField(
        label="Link to",
        max_length=2000,
        assume_scheme="https",
        widget=forms.URLInput(
            attrs={
                **_INPUT,
                "placeholder": "https://example.com/page",
                "required": True,
            }
        ),
    )
    vanity = forms.CharField(
        label="Short name",
        required=False,
        max_length=64,
        widget=forms.TextInput(
            attrs={**_INPUT, "placeholder": "easter-service", "autocomplete": "off"}
        ),
    )
    note = forms.CharField(
        label="Note",
        required=False,
        max_length=200,
        widget=forms.TextInput(
            attrs={**_INPUT, "placeholder": "What this link is for"}
        ),
    )

    def clean_destination(self):
        url = self.cleaned_data["destination"].strip()
        if not url.lower().startswith(("http://", "https://")):
            raise forms.ValidationError(
                "Enter a web address starting with http:// or https://."
            )
        return url

    def clean_vanity(self):
        vanity = (self.cleaned_data.get("vanity") or "").strip()
        if vanity and not _VANITY_RE.match(vanity):
            raise forms.ValidationError(
                "Use letters, numbers, hyphens, or underscores, and start with a letter or number."
            )
        return vanity

    def clean_note(self):
        return (self.cleaned_data.get("note") or "").strip()
