from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("bookmarks", "0114_bundle_icons"),
    ]

    operations = [
        migrations.AddField(
            model_name="bookmarkbundle",
            name="view_mode",
            field=models.CharField(
                blank=True,
                choices=[
                    ("", "Follow global"),
                    ("list", "Default"),
                    ("compact", "Compact"),
                    ("table", "Table"),
                ],
                default="",
                max_length=16,
                verbose_name="List view",
            ),
        ),
        migrations.AddField(
            model_name="bookmarkbundle",
            name="table_columns",
            field=models.JSONField(
                blank=True, default=list, verbose_name="Table columns"
            ),
        ),
    ]
