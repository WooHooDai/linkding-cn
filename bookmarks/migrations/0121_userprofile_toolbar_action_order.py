from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("bookmarks", "0120_bookmarkasset_waiting_snapshot"),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="toolbar_action_order",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
