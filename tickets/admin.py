from django.contrib import admin

from .models import Category, Comment, SLAPolicy, Tag, Ticket, TicketEvent


class CommentInline(admin.TabularInline):
    model = Comment
    extra = 0
    raw_id_fields = ("author",)


class EventInline(admin.TabularInline):
    model = TicketEvent
    extra = 0
    can_delete = False
    readonly_fields = ("actor", "action", "from_value", "to_value", "created_at")


@admin.register(Ticket)
class TicketAdmin(admin.ModelAdmin):
    list_display = ("id", "subject", "status", "priority", "customer", "assignee", "created_at", "resolution_due")
    list_filter = ("status", "priority", "category")
    search_fields = ("subject",)
    raw_id_fields = ("customer", "assignee")
    list_select_related = ("customer", "assignee")
    readonly_fields = ("created_at", "updated_at")
    inlines = [CommentInline, EventInline]


admin.site.register(Category)
admin.site.register(Tag)
admin.site.register(SLAPolicy)
