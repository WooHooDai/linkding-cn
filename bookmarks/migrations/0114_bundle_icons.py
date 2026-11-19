from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("bookmarks", "0113_bundle_filters_enabled"),
    ]

    operations = [
        migrations.AddField(
            model_name="bookmarkbundle",
            name="icon",
            field=models.CharField(blank=True, max_length=8, verbose_name="Icon"),
        ),
        migrations.AddField(
            model_name="bookmarkbundle",
            name="icon_name",
            field=models.CharField(blank=True, max_length=128, verbose_name="Icon"),
        ),
    ]
