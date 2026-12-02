from django.contrib.auth import get_user_model
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from . import lifecycle, sla
from .models import Category, Comment, Priority, SLAPolicy, Status, Tag, Ticket, TicketEvent

User = get_user_model()


class UserSummarySerializer(serializers.ModelSerializer):
    full_name = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["id", "username", "full_name", "role"]

    def get_full_name(self, obj) -> str:
        return obj.get_full_name() or obj.username


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name", "description"]


class TagSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tag
        fields = ["id", "name"]


class SLAPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = SLAPolicy
        fields = ["id", "priority", "first_response_minutes", "resolution_minutes"]

    def validate(self, attrs):
        first = attrs.get("first_response_minutes", getattr(self.instance, "first_response_minutes", 0))
        resolution = attrs.get("resolution_minutes", getattr(self.instance, "resolution_minutes", 0))
        if resolution < first:
            raise serializers.ValidationError("resolution_minutes must be >= first_response_minutes.")
        return attrs


class TicketListSerializer(serializers.ModelSerializer):
    """Everything the queue view shows. Every relation here must be in querysets.LIST_RELATED
    or prefetched, otherwise the list endpoint goes N+1."""

    customer = UserSummarySerializer(read_only=True)
    assignee = UserSummarySerializer(read_only=True)
    category = serializers.CharField(source="category.name", default=None, read_only=True)
    tags = serializers.SlugRelatedField(slug_field="name", many=True, read_only=True)
    sla_status = serializers.SerializerMethodField()

    class Meta:
        model = Ticket
        fields = [
            "id",
            "subject",
            "status",
            "priority",
            "customer",
            "assignee",
            "category",
            "tags",
            "created_at",
            "updated_at",
            "first_response_due",
            "resolution_due",
            "sla_status",
        ]

    def get_sla_status(self, obj) -> str:
        return sla.overall_state(obj)


class TicketDetailSerializer(TicketListSerializer):
    allowed_transitions = serializers.SerializerMethodField()
    first_response_sla = serializers.SerializerMethodField()
    resolution_sla = serializers.SerializerMethodField()

    class Meta(TicketListSerializer.Meta):
        fields = TicketListSerializer.Meta.fields + [
            "description",
            "first_responded_at",
            "resolved_at",
            "closed_at",
            "first_response_sla",
            "resolution_sla",
            "allowed_transitions",
        ]

    def get_allowed_transitions(self, obj) -> list[str]:
        return lifecycle.allowed_transitions(obj, self.context["request"].user)

    def get_first_response_sla(self, obj) -> str:
        return sla.first_response_state(obj)

    def get_resolution_sla(self, obj) -> str:
        return sla.resolution_state(obj)


class TicketWriteSerializer(serializers.ModelSerializer):
    STAFF_ONLY_FIELDS = ("customer", "assignee", "priority")

    tags = serializers.SlugRelatedField(slug_field="name", many=True, queryset=Tag.objects.all(), required=False)
    customer = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), required=False)
    assignee = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), required=False, allow_null=True)
    priority = serializers.ChoiceField(choices=Priority.choices, required=False)

    class Meta:
        model = Ticket
        fields = ["id", "subject", "description", "priority", "category", "tags", "customer", "assignee"]

    def validate(self, attrs):
        user = self.context["request"].user
        if user.is_customer_role:
            blocked = [f for f in self.STAFF_ONLY_FIELDS if f in attrs]
            # Customers may pick a priority when they raise a ticket, not change it later.
            if self.instance is None and blocked == ["priority"]:
                blocked = []
            if blocked:
                raise PermissionDenied(f"Customers cannot set: {', '.join(blocked)}.")
        elif self.instance is None and "customer" not in attrs:
            raise serializers.ValidationError({"customer": "Required when an agent or admin raises a ticket."})
        if attrs.get("customer") is not None and not attrs["customer"].is_customer_role:
            raise serializers.ValidationError({"customer": "Must be a customer account."})
        if attrs.get("assignee") is not None and not attrs["assignee"].is_staff_role:
            raise serializers.ValidationError({"assignee": "Must be an agent or admin."})
        return attrs

    def create(self, validated_data):
        user = self.context["request"].user
        return lifecycle.create_ticket(actor=user, **validated_data)

    def update(self, instance, validated_data):
        user = self.context["request"].user
        if "assignee" in validated_data:
            lifecycle.assign(instance, validated_data.pop("assignee"), user)
        if "priority" in validated_data:
            lifecycle.change_priority(instance, validated_data.pop("priority"), user)
        tags = validated_data.pop("tags", None)
        changed = [f for f, v in validated_data.items() if getattr(instance, f) != v]
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if changed:
            instance.save()
            TicketEvent.objects.create(
                ticket=instance, actor=user, action=TicketEvent.Action.UPDATED, to_value=", ".join(changed)
            )
        if tags is not None:
            instance.tags.set(tags)
        return instance


class TransitionSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=Status.choices)


class AssignSerializer(serializers.Serializer):
    assignee = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), allow_null=True)


class CommentSerializer(serializers.ModelSerializer):
    author = UserSummarySerializer(read_only=True)

    class Meta:
        model = Comment
        fields = ["id", "author", "body", "is_internal", "created_at"]
        read_only_fields = ["id", "author", "created_at"]


class TicketEventSerializer(serializers.ModelSerializer):
    actor = UserSummarySerializer(read_only=True)

    class Meta:
        model = TicketEvent
        fields = ["id", "actor", "action", "from_value", "to_value", "created_at"]
