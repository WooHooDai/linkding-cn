from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("bookmarks", "0124_userprofile_display_author"),
    ]

    operations = [
        migrations.AddField(
            model_name="bookmark",
            name="purge_after",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
    ]
