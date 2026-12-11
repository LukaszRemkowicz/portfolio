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
                help_text="MP4 (H.264) or WebM, max 100 MB, best exported at about 1080p. Plays instead of the image; the cover is made from the first frame.",
                upload_to="timelapses/",
                validators=[
                    django.core.validators.FileExtensionValidator(["mp4", "webm"]),
                    astrophotography.models.validate_timelapse_size,
                ],
                verbose_name="Timelapse",
            ),
        ),
    ]
