from django import forms
from django.contrib.auth import get_user_model

from .models import Category, Priority, Tag

User = get_user_model()


class TicketForm(forms.Form):
    subject = forms.CharField(max_length=200)
    description = forms.CharField(widget=forms.Textarea(attrs={"rows": 6}))
    priority = forms.ChoiceField(choices=Priority.choices, initial=Priority.MEDIUM)
    category = forms.ModelChoiceField(queryset=Category.objects.all(), required=False)
    tags = forms.ModelMultipleChoiceField(queryset=Tag.objects.all(), required=False)
    customer = forms.ModelChoiceField(
        queryset=User.objects.filter(role=User.Role.CUSTOMER, is_active=True).order_by("username"),
        required=False,
        help_text="Required when raising a ticket on behalf of a customer.",
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if user.is_customer_role:
            del self.fields["customer"]
            del self.fields["tags"]
        for field in self.fields.values():
            css = "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            field.widget.attrs.setdefault("class", css)

    def clean(self):
        data = super().clean()
        if self.user.is_staff_role and not data.get("customer"):
            self.add_error("customer", "Pick the customer this ticket is for.")
        return data


class CommentForm(forms.Form):
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}))
    is_internal = forms.BooleanField(required=False)
