import django.core.validators
from django.db import migrations, models

import astrophotography.models


class Migration(migrations.Migration):
    dependencies = [
        ("astrophotography", "0023_rename_astroimage_original_format_role"),
    ]

    operations = [
        migrations.AddField(
            model_name="astroimage",
            name="timelapse",
            field=models.FileField(
                blank=True,
                help_text="Optional MP4 or WebM loop, shown instead of the image in detail view. Max 100 MB; upload a ready, web-sized file (e.g. 1080p H.264).",
                upload_to="timelapses/",
                validators=[
                    django.core.validators.FileExtensionValidator(["mp4", "webm"]),
                    astrophotography.models.validate_timelapse_size,
                ],
                verbose_name="Timelapse",
            ),
        ),
    ]
