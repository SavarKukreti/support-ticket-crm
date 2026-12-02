from django.db import migrations

# priority: (first response minutes, resolution minutes)
DEFAULTS = {
    "urgent": (30, 4 * 60),
    "high": (2 * 60, 24 * 60),
    "medium": (8 * 60, 3 * 24 * 60),
    "low": (24 * 60, 7 * 24 * 60),
}


def create_defaults(apps, schema_editor):
    SLAPolicy = apps.get_model("tickets", "SLAPolicy")
    for priority, (first_response, resolution) in DEFAULTS.items():
        SLAPolicy.objects.get_or_create(
            priority=priority,
            defaults={"first_response_minutes": first_response, "resolution_minutes": resolution},
        )


def remove_defaults(apps, schema_editor):
    apps.get_model("tickets", "SLAPolicy").objects.filter(priority__in=DEFAULTS).delete()


class Migration(migrations.Migration):
    dependencies = [("tickets", "0001_initial")]

    operations = [migrations.RunPython(create_defaults, remove_defaults)]
