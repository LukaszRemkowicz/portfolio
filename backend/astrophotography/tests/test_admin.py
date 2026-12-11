import re
from datetime import date
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest
from bs4 import BeautifulSoup
from PIL import Image
from psycopg2.extras import DateRange
from pytest_mock import MockerFixture

from django.contrib.admin.sites import site
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse

from astrophotography.admin import AstroImageAdmin, MainPageLocationAdmin
from astrophotography.models import (
    AstroImage,
    Camera,
    Lens,
    MainPageBackgroundImage,
    MainPageLocation,
    MeteorsMainPageConfig,
    Place,
    Tag,
    Telescope,
    Tracker,
    Tripod,
)
from astrophotography.tests.factories import (
    AstroImageFactory,
    CameraFactory,
    LensFactory,
    MainPageBackgroundImageFactory,
    MainPageLocationFactory,
    PlaceFactory,
    TagFactory,
)
from common.tests.image_helpers import jpeg_field
from core.tasks import process_image_task
from core.tests.factories import ImageVariantFactory
from core.widgets import ThemedRangeWidget
from users.models import User

# Django's test client returns _MonkeyPatchedWSGIResponse, which behaves like
# HttpResponse in these tests. The targeted assignment ignores suppress only the
# "Expected type 'HttpResponse', got '_MonkeyPatchedWSGIResponse'" mismatch.


def translation_apply_async_kwargs(call) -> dict:
    """Return translation task kwargs passed through submit()."""
    return {
        key: value
        for key, value in call.kwargs.items()
        if key not in {"retries", "retry_delay", "task_id"}
    }


def only_translation_apply_async_kwargs(mock_translate_task: MagicMock) -> dict:
    mock_translate_task.assert_called_once()
    return translation_apply_async_kwargs(mock_translate_task.call_args)


@pytest.mark.django_db
class TestAstroImageAdmin:
    CHANGELIST_URL: str = reverse("admin:astrophotography_astroimage_changelist")
    ADD_URL: str = reverse("admin:astrophotography_astroimage_add")
    CHANGE_URL_NAME: str = "admin:astrophotography_astroimage_change"

    def test_admin_change_form_shows_timelapse_field(self, admin_client: Client) -> None:
        image: AstroImage = AstroImageFactory()

        url = reverse(self.CHANGE_URL_NAME, args=[image.pk])
        response: HttpResponse = admin_client.get(url)  # type: ignore[assignment]

        assert response.status_code == 200
        assert 'name="timelapse"' in response.content.decode("utf-8")
        assert "multipart/form-data" in response.content.decode("utf-8")

    def test_admin_list_displays_name(self, admin_client: Client) -> None:
        """
        Verify that the AstroImage list view in Admin displays the translated name.
        """
        # Create an image with an English name
        image: AstroImage = AstroImageFactory()

        # Get the page as admin
        response: HttpResponse = admin_client.get(self.CHANGELIST_URL)  # type: ignore[assignment]

        # Check success
        assert response.status_code == 200

        # Check that the name is in the response content
        content: str = response.content.decode("utf-8")
        assert image.name in content

    def test_save_model_logs_exception_with_object_context(
        self,
        mocker: MockerFixture,
    ) -> None:
        astro_image = AstroImageFactory()
        admin_instance = AstroImageAdmin(AstroImage, site)
        request = RequestFactory().post("/admin/astrophotography/astroimage/")
        form = MagicMock()
        form.cleaned_data = {}
        save_model = mocker.patch(
            "translation.mixins.AutomatedTranslationAdminMixin.save_model",
            side_effect=RuntimeError("save failed"),
        )
        log_exception = mocker.patch("astrophotography.admin.logger.exception")

        with pytest.raises(RuntimeError, match="save failed"):
            admin_instance.save_model(request, astro_image, form, change=True)

        save_model.assert_called_once()
        log_exception.assert_called_once_with(
            "AstroImage admin save failed",
            extra={
                "object_id": str(astro_image.pk),
                "change": True,
            },
        )

    def test_admin_list_displays_number_column(self, admin_client: Client) -> None:
        response: HttpResponse = admin_client.get(self.CHANGELIST_URL)  # type: ignore[assignment]

        assert response.status_code == 200
        admin_instance = AstroImageAdmin(AstroImage, site)
        assert "display_number" in admin_instance.get_list_display(None)

    def test_admin_thumbnail_indicator_needs_a_thumbnail_variant(self) -> None:
        astroimage = AstroImageFactory(original=jpeg_field("admin-thumbnail.jpg", size=(1200, 800)))
        astroimage.variants.all().delete()
        admin_instance = AstroImageAdmin(AstroImage, site)

        assert admin_instance.has_thumbnail_variant(astroimage) is False

        ImageVariantFactory(
            owner=astroimage,
            role="detail",
            width=1280,
            file__filename="admin-detail.webp",
        )

        assert admin_instance.has_thumbnail_variant(astroimage) is False

        ImageVariantFactory(
            owner=astroimage,
            role="thumbnail",
            width=560,
            file__filename="admin-thumb.webp",
        )

        assert admin_instance.has_thumbnail_variant(astroimage) is True

    def test_changelist_does_not_touch_storage(self, admin_client: Client) -> None:
        AstroImageFactory(original=jpeg_field("admin-list.jpg", size=(1200, 800)))

        with patch("core.mixins.file_exists_in_storage") as exists:
            response = admin_client.get(self.CHANGELIST_URL)

        assert response.status_code == 200
        exists.assert_not_called()

    def test_media_fieldset_includes_thumbnail_variant_preview(self) -> None:
        admin_instance = AstroImageAdmin(AstroImage, site)

        assert "thumbnail_variant_preview" in admin_instance.readonly_fields
        assert any(
            str(title) == "Media" and "thumbnail_variant_preview" in options["fields"]
            for title, options in admin_instance.fieldsets
        )

    def test_thumbnail_variant_preview_links_generated_thumbnail(self) -> None:
        image = AstroImageFactory(original=jpeg_field("admin-media.jpg", size=(1200, 800)))
        image.variants.all().delete()
        ImageVariantFactory(
            owner=image,
            role="thumbnail",
            width=560,
            file__filename="admin-media-thumb.webp",
        )
        admin_instance = AstroImageAdmin(AstroImage, site)

        preview = str(admin_instance.thumbnail_variant_preview(image))

        assert "admin-media-thumb" in preview
        assert ".webp" in preview
        assert "<a " in preview

    def test_admin_list_numbers_are_reversed_while_order_stays_newest_added_first(
        self, admin_user: User
    ) -> None:
        older_image = AstroImageFactory(capture_date=date(2024, 1, 2))
        newer_image = AstroImageFactory(capture_date=date(2024, 1, 1))

        factory = RequestFactory()
        request = factory.get(self.CHANGELIST_URL)
        request.user = admin_user

        admin_instance = AstroImageAdmin(AstroImage, site)
        queryset = list(admin_instance.get_queryset(request))

        assert [image.pk for image in queryset[:2]] == [newer_image.pk, older_image.pk]
        assert admin_instance.display_number(queryset[0]) == "2"
        assert admin_instance.display_number(queryset[1]) == "1"

    def test_admin_changelist_renders_newest_added_image_before_older_one(
        self, admin_client: Client
    ) -> None:
        older_image = AstroImageFactory(name="ORDER_OLD", capture_date=date(2026, 4, 20))
        newer_image = AstroImageFactory(name="ORDER_NEW", capture_date=date(2020, 1, 1))

        response: HttpResponse = admin_client.get(self.CHANGELIST_URL)  # type: ignore[assignment]

        assert response.status_code == 200
        content = response.content.decode("utf-8")
        table_body = content.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
        assert newer_image.name in table_body
        assert older_image.name in table_body
        assert table_body.index(newer_image.name) < table_body.index(older_image.name)

    def test_admin_changelist_filters_search_and_add_button_layout(
        self, admin_client: Client
    ) -> None:
        TagFactory(name="Layout tag")
        AstroImageFactory(name="Layout image")

        response: HttpResponse = admin_client.get(self.CHANGELIST_URL)  # type: ignore[assignment]

        assert response.status_code == 200
        soup = BeautifulSoup(response.content, "html.parser")
        search_form = soup.select_one("#changelist-search")
        assert search_form is not None
        assert "astroimage-filter-row" in search_form.get("class", [])

        filter_names = [
            select.get("data-name") for select in search_form.select("select.search-filter")
        ]
        assert filter_names == ["tags"]

        searchbar = search_form.select_one("#searchbar")
        assert searchbar is not None
        assert str(search_form).index('data-name="tags"') < str(search_form).index('id="searchbar"')

        actions_row = soup.select_one(".change-list-actions")
        assert actions_row is not None
        assert actions_row.select_one(".astroimage-action-left") is not None
        add_link = actions_row.select_one('a[href$="/admin/astrophotography/astroimage/add/"]')
        assert add_link is not None
        assert len(soup.select('a[href$="/admin/astrophotography/astroimage/add/"]')) == 1
        actions_html = str(actions_row)
        assert actions_html.index("action-counter") < actions_html.index(
            "/admin/astrophotography/astroimage/add/"
        )
        content = response.content.decode("utf-8")
        assert "grid-template-columns: minmax(220px, 260px) minmax(260px, 420px) auto" in content
        assert "justify-content: space-between" in content

    def test_admin_change_page_displays_fields(self, admin_client: Client) -> None:
        """
        Verify that the AstroImage change page loads without errors and shows translated fields.
        """
        image: AstroImage = AstroImageFactory()
        url: str = reverse(self.CHANGE_URL_NAME, args=[image.pk])

        response: HttpResponse = admin_client.get(url)  # type: ignore[assignment]

        assert response.status_code == 200
        content: str = response.content.decode("utf-8")
        assert image.name in content

    def test_admin_add_page_includes_media_script_and_timelapse_accept(
        self, admin_client: Client
    ) -> None:
        response: HttpResponse = admin_client.get(self.ADD_URL)  # type: ignore[assignment]

        content: str = response.content.decode("utf-8")
        assert "/static/core/js/astroimage_media_admin.js" in content
        assert re.search(r'<input[^>]*name="timelapse"[^>]*accept="video/mp4,video/webm"', content)

    def test_admin_add_saves_image_and_timelapse_together(self, admin_client: Client) -> None:
        data = {
            "name": "Poster and video",
            "capture_date": "2024-01-01",
            "celestial_object": "Landscape",
            "original_upload": jpeg_field("poster.jpg"),
            "timelapse": SimpleUploadedFile("clip.mp4", b"\x00\x00fake", "video/mp4"),
        }
        response = admin_client.post(self.ADD_URL, data)

        assert response.status_code == 302, getattr(response, "context", None) and (
            response.context["adminform"].form.errors
        )
        image = AstroImage.objects.get(translations__name="Poster and video")
        assert image.original
        assert image.timelapse.name.endswith(".mp4")

    def test_admin_add_saves_tags(self, admin_client: Client) -> None:
        tags = [TagFactory(), TagFactory()]
        data = {
            "name": "Tagged on create",
            "capture_date": "2024-01-01",
            "celestial_object": "Landscape",
            "original_upload": jpeg_field("poster.jpg"),
            "tags": [str(tag.pk) for tag in tags],
        }
        response = admin_client.post(self.ADD_URL, data)

        assert response.status_code == 302
        image = AstroImage.objects.get(translations__name="Tagged on create")
        assert set(image.tags.all()) == set(tags)

    def test_admin_timelapse_turns_zoom_off(self, admin_client: Client) -> None:
        data = {
            "name": "Zoomed video",
            "capture_date": "2024-01-01",
            "celestial_object": "Landscape",
            "zoom": "on",
            "original_upload": jpeg_field("poster.jpg"),
            "timelapse": SimpleUploadedFile("clip.mp4", b"\x00\x00fake", "video/mp4"),
        }
        response = admin_client.post(self.ADD_URL, data)

        assert response.status_code == 302
        assert AstroImage.objects.get(translations__name="Zoomed video").zoom is False

    def test_admin_timelapse_without_cover_reports_on_timelapse_field(
        self, admin_client: Client
    ) -> None:
        data = {
            "name": "No cover",
            "capture_date": "2024-01-01",
            "celestial_object": "Landscape",
            "timelapse": SimpleUploadedFile("clip.mp4", b"\x00\x00fake", "video/mp4"),
        }
        response = admin_client.post(self.ADD_URL, data)

        assert response.status_code == 200
        errors = response.context["adminform"].form.errors  # type: ignore[attr-defined]
        assert "original_upload" not in errors
        assert "timelapse" in errors

    def test_admin_add_page_includes_upload_progress_assets(self, admin_client: Client) -> None:
        response: HttpResponse = admin_client.get(self.ADD_URL)  # type: ignore[assignment]

        assert response.status_code == 200
        content: str = response.content.decode("utf-8")
        assert "/static/astrophotography/js/admin_upload_progress.js" in content
        assert "/static/astrophotography/css/admin_upload_progress.css" in content

    def test_admin_add_page_uses_admin_date_widget_for_capture_date(
        self, admin_client: Client
    ) -> None:
        response: HttpResponse = admin_client.get(self.ADD_URL)  # type: ignore[assignment]

        assert response.status_code == 200
        content = response.content.decode("utf-8")
        assert 'name="capture_date"' in content
        assert 'class="themed-date-widget__input"' in content
        assert 'data-themed-date-widget="true"' in content
        assert "admin/js/admin/DateTimeShortcuts.js" not in content
        assert "admin/js/calendar.js" not in content
        assert "core/vendor/air-datepicker/3.6.0/air-datepicker.css" in content
        assert "core/css/themed_date_widget_v3.css" in content
        assert "core/vendor/air-datepicker/3.6.0/air-datepicker.js" in content
        assert "core/js/themed_date_widget_v3.js" in content
        assert "core/css/admin_date_clean.css" not in content

    def test_admin_add_invalid_submission_keeps_admin_date_widget_for_capture_date(
        self, admin_client: Client
    ) -> None:
        place = PlaceFactory()
        image_file = BytesIO()
        image = Image.new("RGB", (100, 100), color="black")
        image.save(image_file, "jpeg")
        image_file.name = "invalid_add_date.jpg"
        image_file.seek(0)

        response: HttpResponse = admin_client.post(  # type: ignore[assignment]
            self.ADD_URL,
            {
                "name": "Missing Date",
                "original_upload": image_file,
                "place": place.pk,
                "zoom": "True",
                "celestial_object": "Landscape",
            },
            format="multipart",
        )

        assert response.status_code == 200
        content = response.content.decode("utf-8")
        assert 'name="capture_date"' in content
        assert 'class="themed-date-widget__input"' in content
        assert 'data-themed-date-widget="true"' in content
        assert "admin/js/admin/DateTimeShortcuts.js" not in content
        assert "admin/js/calendar.js" not in content
        assert "core/vendor/air-datepicker/3.6.0/air-datepicker.css" in content
        assert "core/css/themed_date_widget_v3.css" in content
        assert "core/vendor/air-datepicker/3.6.0/air-datepicker.js" in content
        assert "core/js/themed_date_widget_v3.js" in content

    def test_admin_change_page_filtering_pl(self, admin_client: Client) -> None:
        """
        Verify that non-translatable fields are hidden when editing 'pl' language.
        """
        image: AstroImage = AstroImageFactory()
        # Explicit use of hardcoded string for clarity if requested, or keep refactored
        url: str = reverse(self.CHANGE_URL_NAME, args=[image.pk])

        # Request with language=pl
        response: HttpResponse = admin_client.get(  # type: ignore[assignment]
            url, {"language": "pl"}
        )

        assert response.status_code == 200
        content: str = response.content.decode("utf-8")

        # Translatable field SHOULD be present (label "Name" or value)
        assert "Name" in content

        # Shared fields SHOULD NOT be present
        assert "Capture Date" not in content
        assert "Place/City" not in content
        assert "Astrobin URL" not in content

    def test_admin_changelist_delete_selected_removes_astroimage(
        self, admin_client: Client
    ) -> None:
        image = AstroImageFactory()

        confirmation_response: HttpResponse = admin_client.post(  # type: ignore[assignment]
            self.CHANGELIST_URL,
            {"action": "delete_selected", "_selected_action": [str(image.pk)]},
        )
        assert confirmation_response.status_code == 200

        delete_response: HttpResponse = admin_client.post(  # type: ignore[assignment]
            self.CHANGELIST_URL,
            {
                "action": "delete_selected",
                "_selected_action": [str(image.pk)],
                "post": "yes",
            },
            follow=True,
        )

        assert delete_response.status_code == 200
        assert not AstroImage.objects.filter(pk=image.pk).exists()

    def test_admin_changelist_delete_selected_removes_astroimage_with_variants(
        self, admin_client: Client
    ) -> None:
        image = AstroImageFactory(original=jpeg_field("delete-with-variants.jpg", size=(1200, 800)))
        process_image_task("astrophotography", "AstroImage", image.pk)
        image.refresh_from_db()
        assert image.variants.exists()

        confirmation_response: HttpResponse = admin_client.post(  # type: ignore[assignment]
            self.CHANGELIST_URL,
            {"action": "delete_selected", "_selected_action": [str(image.pk)]},
        )
        assert confirmation_response.status_code == 200

        delete_response: HttpResponse = admin_client.post(  # type: ignore[assignment]
            self.CHANGELIST_URL,
            {
                "action": "delete_selected",
                "_selected_action": [str(image.pk)],
                "post": "yes",
            },
            follow=True,
        )

        assert delete_response.status_code == 200
        assert not AstroImage.objects.filter(pk=image.pk).exists()

    def test_admin_add_creates_object(self, admin_client: Client) -> None:
        """
        Verify that submitting the AstroImage add form successfully creates a new object
        with all attributes and the uploaded file.
        """
        place: Place = PlaceFactory()

        # Create a mock image file
        image_file = BytesIO()
        image = Image.new("RGB", (100, 100), color="black")
        image.save(image_file, "jpeg")
        image_file.name = "test_nebula.jpg"
        image_file.seek(0)

        data = {
            "name": "Test Orion Nebula",
            "description": "A very bright test nebula",
            "original_upload": image_file,
            "place": place.pk,
            "capture_date": "2026-01-01",
            "zoom": "True",
            "celestial_object": "Landscape",
            # Additional relationships can be posted as lists if many-to-many
        }

        response: HttpResponse = admin_client.post(  # type: ignore[assignment]
            self.ADD_URL, data, format="multipart"
        )

        # The admin should save and redirect to the changelist
        if response.status_code == 200:
            form = response.context_data.get("adminform")
            errors = form.form.errors if form else "No form errors found"
            pytest.fail(f"Form submission failed with errors: {errors}")
        assert response.status_code == 302
        assert AstroImage.objects.filter(translations__name="Test Orion Nebula").exists()
        created_image = AstroImage.objects.get(translations__name="Test Orion Nebula")
        assert created_image.place == place
        assert created_image.celestial_object == "Landscape"


@pytest.mark.django_db
class TestEquipmentAdmin:
    CAMERA_ADD_URL: str = reverse("admin:astrophotography_camera_add")
    LENS_ADD_URL: str = reverse("admin:astrophotography_lens_add")
    TELESCOPE_ADD_URL: str = reverse("admin:astrophotography_telescope_add")
    TRACKER_ADD_URL: str = reverse("admin:astrophotography_tracker_add")
    TRIPOD_ADD_URL: str = reverse("admin:astrophotography_tripod_add")
    CAMERA_CHANGELIST_URL: str = reverse("admin:astrophotography_camera_changelist")
    LENS_CHANGELIST_URL: str = reverse("admin:astrophotography_lens_changelist")
    CAMERA_CHANGE_URL_NAME: str = "admin:astrophotography_camera_change"
    LENS_CHANGE_URL_NAME: str = "admin:astrophotography_lens_change"

    @pytest.mark.parametrize(
        ("url", "model_class", "model_value"),
        [
            (CAMERA_ADD_URL, Camera, "Sony A7S III"),
            (LENS_ADD_URL, Lens, "Sony FE 35mm f/1.4"),
            (TELESCOPE_ADD_URL, Telescope, "RedCat 51"),
            (TRACKER_ADD_URL, Tracker, "Star Adventurer GTi"),
            (TRIPOD_ADD_URL, Tripod, "Benro Mach3"),
        ],
    )
    def test_equipment_admin_add(
        self,
        admin_client: Client,
        url: str,
        model_class: type[Camera | Lens | Telescope | Tracker | Tripod],
        model_value: str,
    ) -> None:
        data = {"model": model_value}
        response: HttpResponse = admin_client.post(url, data)  # type: ignore[assignment]
        assert response.status_code == 302, f"Failed to add {model_class.__name__}"
        assert model_class.objects.filter(model=model_value).exists()

    def test_camera_list_display(self, admin_client: Client) -> None:
        camera: Camera = CameraFactory(model="Nikon Z6 Mod")
        response: HttpResponse = admin_client.get(  # type: ignore[assignment]
            self.CAMERA_CHANGELIST_URL
        )
        assert response.status_code == 200
        assert camera.model in response.content.decode("utf-8")

    def test_camera_change_view(self, admin_client: Client) -> None:
        camera: Camera = CameraFactory()
        response: HttpResponse = admin_client.get(  # type: ignore[assignment]
            reverse(self.CAMERA_CHANGE_URL_NAME, args=[camera.pk])
        )
        assert response.status_code == 200

    def test_lens_list_display(self, admin_client: Client) -> None:
        lens: Lens = LensFactory(model="Nikkor Z 20mm f/1.8")
        response: HttpResponse = admin_client.get(  # type: ignore[assignment]
            self.LENS_CHANGELIST_URL
        )
        assert response.status_code == 200
        assert lens.model in response.content.decode("utf-8")

    def test_lens_change_view(self, admin_client: Client) -> None:
        lens: Lens = LensFactory()
        response: HttpResponse = admin_client.get(  # type: ignore[assignment]
            reverse(self.LENS_CHANGE_URL_NAME, args=[lens.pk])
        )
        assert response.status_code == 200


@pytest.mark.django_db
class TestMainPageBackgroundImageAdmin:
    CHANGELIST_URL: str = reverse("admin:astrophotography_mainpagebackgroundimage_changelist")
    CHANGE_URL_NAME: str = "admin:astrophotography_mainpagebackgroundimage_change"

    def test_admin_changelist_view(self, admin_client: Client) -> None:
        response: HttpResponse = admin_client.get(self.CHANGELIST_URL)  # type: ignore[assignment]
        assert response.status_code == 200
        assert "Main Page Background" in response.content.decode("utf-8")

    def test_admin_change_view(self, admin_client: Client) -> None:

        img: Image.Image = Image.new("RGB", (1, 1), color="red")
        img_io: BytesIO = BytesIO()
        img.save(img_io, format="PNG")
        img_io.seek(0)
        image_file: SimpleUploadedFile = SimpleUploadedFile(
            "test_bg_admin.png", img_io.read(), content_type="image/png"
        )

        bg_image: MainPageBackgroundImage = MainPageBackgroundImageFactory(original=image_file)
        bg_image.set_current_language("en")
        bg_image.name = "Admin Existing BG"
        bg_image.save()

        url: str = reverse(self.CHANGE_URL_NAME, args=[bg_image.pk])
        response: HttpResponse = admin_client.get(url)  # type: ignore[assignment]

        assert response.status_code == 200
        assert "Admin Existing BG" in response.content.decode("utf-8")

    def test_admin_change_view_uses_secure_file_widget(self, admin_client: Client) -> None:
        bg_image: MainPageBackgroundImage = MainPageBackgroundImageFactory()
        url: str = reverse(self.CHANGE_URL_NAME, args=[bg_image.pk])

        response: HttpResponse = admin_client.get(url)  # type: ignore[assignment]

        assert response.status_code == 200
        content = response.content.decode("utf-8")
        assert 'class="secure-file-currently"' in content
        expected_url = reverse(
            "admin-generic-secure-media",
            kwargs={
                "app_label": "astrophotography",
                "model_name": "mainpagebackgroundimage",
                "pk": str(bg_image.pk),
                "field_name": "original",
            },
        )
        assert expected_url in content

    def test_admin_change_view_shows_sidebar_image_preview(self, admin_client: Client) -> None:
        bg_image: MainPageBackgroundImage = MainPageBackgroundImageFactory()
        url: str = reverse(self.CHANGE_URL_NAME, args=[bg_image.pk])

        response: HttpResponse = admin_client.get(url)  # type: ignore[assignment]

        assert response.status_code == 200
        content = response.content.decode("utf-8")
        assert "Image Preview" in content
        assert 'class="sidebar-image-preview"' in content

    def test_admin_add_creates_object(self, admin_client: Client) -> None:
        url: str = reverse("admin:astrophotography_mainpagebackgroundimage_add")
        image_file = BytesIO()
        image = Image.new("RGB", (100, 100), color="black")
        image.save(image_file, "jpeg")
        image_file.name = "test_bg.jpg"
        image_file.seek(0)
        data = {"name": "Test Background Entry", "original_upload": image_file}
        response: HttpResponse = admin_client.post(  # type: ignore[assignment]
            url, data, format="multipart"
        )
        if response.status_code == 200:
            form = response.context_data.get("adminform")
            errors = form.form.errors if form else "No form errors found"
            pytest.fail(f"Form submission failed with errors: {errors}")
        assert response.status_code == 302
        assert MainPageBackgroundImage.objects.filter(
            translations__name="Test Background Entry"
        ).exists()


@pytest.mark.django_db
class TestPlaceAdmin:
    ADD_URL: str = reverse("admin:astrophotography_place_add")
    CHANGE_URL_NAME: str = "admin:astrophotography_place_change"

    def test_save_model_triggers_translation_on_create(
        self,
        admin_client: Client,
        mocker: MockerFixture,
        mock_translate_task: MagicMock,
        mock_get_available_languages: MagicMock,
    ) -> None:
        """Test that creating a new Place via Admin triggers translation task."""

        with override_settings(DEFAULT_APP_LANGUAGE="en"):
            response: HttpResponse = admin_client.post(  # type: ignore[assignment]
                self.ADD_URL,
                {"name": "New Test Place", "country": "US", "_save": "Save"},
            )
            assert response.status_code == 302  # Redirect on success

        # Verify Place exists
        place: Place = Place.objects.get(translations__name="New Test Place")
        assert place.country == "US"

        # Verify task was dispatched
        # We expect one call for 'pl' (since 'en' is default)
        kwargs = only_translation_apply_async_kwargs(mock_translate_task)
        assert kwargs["model_name"] == "astrophotography.Place"
        assert kwargs["instance_pk"] == place.pk
        assert kwargs["language_code"] == "pl"
        assert kwargs["method_name"] == "translate_place"

    def test_save_model_triggers_translation_on_name_change(
        self,
        admin_client: Client,
        mocker: MockerFixture,
        mock_translate_task: MagicMock,
        mock_get_available_languages: MagicMock,
    ) -> None:
        """Test that updating Place name via Admin triggers translation task."""

        with override_settings(DEFAULT_APP_LANGUAGE="en"):
            # 1. Create initial place
            place: Place = PlaceFactory(name="Greece", country="GR")

            url: str = reverse(self.CHANGE_URL_NAME, args=[place.pk])
            data: dict[str, str] = {"name": "New Greece", "country": "GR", "_save": "Save"}

            response: HttpResponse = admin_client.post(url, data)  # type: ignore[assignment]
        assert response.status_code == 302

        # Verify task dispatched
        kwargs = only_translation_apply_async_kwargs(mock_translate_task)
        assert kwargs["model_name"] == "astrophotography.Place"
        assert kwargs["instance_pk"] == place.pk
        assert kwargs["language_code"] == "pl"
        assert kwargs["method_name"] == "translate_place"

    def test_save_model_does_not_trigger_translation_if_no_name_change(
        self, admin_client: Client, mock_translate_task: MagicMock
    ) -> None:
        """Test that translation is triggered when target language differs from BASE."""

        # 1. Create initial place with English (BASE) and Polish translation
        place: Place = PlaceFactory(name="Italy", country="IT")

        # Add Polish translation that differs from BASE
        place.set_current_language("pl")
        place.name = "Włochy"
        place.save()

        # Reset the mock after initial creation
        mock_translate_task.reset_mock()

        # 2. Update the place (change country, not name)
        url: str = reverse(self.CHANGE_URL_NAME, args=[place.pk])
        data: dict[str, str] = {
            "name": "Italy",  # Unchanged
            "country": "GR",  # Changed country
            "_save": "Save",
        }

        response: HttpResponse = admin_client.post(url, data)  # type: ignore[assignment]
        assert response.status_code == 302

        # Verify task WAS NOT called because name did not change
        mock_translate_task.assert_not_called()

    def test_country_field_is_translated(self, admin_client: Client) -> None:
        """
        Verify that the Country field uses Select2Widget and language is activated for Polish.
        """
        # "PL" -> "Poland" in English, "Polska" in Polish
        place: Place = PlaceFactory(name="Poland", country="PL")
        url: str = reverse(self.CHANGE_URL_NAME, args=[place.pk])

        # Request with language=pl
        # This triggers changeform_view which should activate 'pl' language
        response: HttpResponse = admin_client.get(  # type: ignore[assignment]
            url, {"language": "pl"}
        )

        assert response.status_code == 200
        content: str = response.content.decode("utf-8")

        # Verify country field is present with Select2 widget
        assert 'name="country"' in content
        assert "themed-select2" in content

        # Verify page language is Polish (title should be in Polish)
        assert 'lang="pl"' in content

    def test_admin_add_creates_object(self, admin_client: Client) -> None:
        url: str = self.ADD_URL
        data = {"name": "Test Location", "country": "PL", "is_region": "True"}
        response: HttpResponse = admin_client.post(url, data)  # type: ignore[assignment]
        if response.status_code == 200:
            form = response.context_data.get("adminform")
            errors = form.form.errors if form else "No form errors found"
            pytest.fail(f"Form submission failed with errors: {errors}")
        assert response.status_code == 302
        assert Place.objects.filter(translations__name="Test Location").exists()


@pytest.mark.django_db
def test_translatable_admin_bulk_delete_logs_completion(
    rf: RequestFactory,
    mocker: MockerFixture,
) -> None:
    tags = [TagFactory(), TagFactory()]
    selected_ids = [tag.pk for tag in tags]
    admin_instance = site._registry[Tag]
    log_info = mocker.patch("astrophotography.admin.logger.info")

    admin_instance.delete_queryset(
        rf.post("/admin/astrophotography/tag/"),
        Tag.objects.filter(pk__in=selected_ids),
    )

    assert not Tag.objects.filter(pk__in=selected_ids).exists()
    log_info.assert_called_once_with(
        "Admin bulk delete complete",
        extra={
            "model_name": "astrophotography.Tag",
            "object_count": 2,
            "object_ids": selected_ids,
        },
    )


class TestMainPageBackgroundImageAdminActions:
    ADD_URL: str = reverse("admin:astrophotography_mainpagebackgroundimage_add")
    CHANGE_URL_NAME: str = "admin:astrophotography_mainpagebackgroundimage_change"

    def test_save_model_triggers_translation_on_create(
        self,
        admin_client: Client,
        mocker: MockerFixture,
        mock_translate_task: MagicMock,
        mock_get_available_languages: MagicMock,
    ) -> None:
        with override_settings(DEFAULT_APP_LANGUAGE="en"):
            img: Image.Image = Image.new("RGB", (1, 1), color="red")
            img_io: BytesIO = BytesIO()
            img.save(img_io, format="PNG")
            img_io.seek(0)
            image_file: SimpleUploadedFile = SimpleUploadedFile(
                "test_bg.png", img_io.read(), content_type="image/png"
            )

            response: HttpResponse = admin_client.post(  # type: ignore[assignment]
                self.ADD_URL,
                {"name": "Test Background", "original_upload": image_file, "_save": "Save"},
            )
            assert response.status_code == 302  # Redirect on success

        bg: MainPageBackgroundImage = MainPageBackgroundImage.objects.get(
            translations__name="Test Background"
        )

        kwargs = only_translation_apply_async_kwargs(mock_translate_task)
        assert kwargs["model_name"] == "astrophotography.MainPageBackgroundImage"
        assert kwargs["instance_pk"] == bg.pk
        assert kwargs["language_code"] == "pl"
        assert kwargs["method_name"] == "translate_main_page_background_image"

    def test_save_model_triggers_translation_on_name_change(
        self,
        admin_client: Client,
        mocker: MockerFixture,
        mock_translate_task: MagicMock,
        mock_get_available_languages: MagicMock,
    ) -> None:
        """Test that updating MainPageBackgroundImage name via Admin triggers translation task."""

        with override_settings(DEFAULT_APP_LANGUAGE="en"):
            bg: MainPageBackgroundImage = MainPageBackgroundImageFactory(name="Old Name")

            url: str = reverse(self.CHANGE_URL_NAME, args=[bg.pk])
            data: dict[str, str] = {"name": "New Name", "_save": "Save"}

            response: HttpResponse = admin_client.post(url, data)  # type: ignore[assignment]
        assert response.status_code == 302

        kwargs = only_translation_apply_async_kwargs(mock_translate_task)
        assert kwargs["model_name"] == "astrophotography.MainPageBackgroundImage"
        assert kwargs["instance_pk"] == bg.pk
        assert kwargs["language_code"] == "pl"
        assert kwargs["method_name"] == "translate_main_page_background_image"

    def test_save_model_does_not_trigger_translation_if_no_name_change(
        self, admin_client: Client, mock_translate_task: MagicMock
    ) -> None:
        """Test that translation is NOT triggered when the name doesn't change."""

        bg: MainPageBackgroundImage = MainPageBackgroundImageFactory(name="Test BG")

        bg.set_current_language("pl")
        bg.name = "Testowe Tlo"
        bg.save()

        bg.set_current_language("en")
        mock_translate_task.reset_mock()

        url: str = reverse(self.CHANGE_URL_NAME, args=[bg.pk])

        with override_settings(DEFAULT_APP_LANGUAGE="en"):
            replacement_image = BytesIO()
            Image.new("RGB", (100, 100), color="black").save(replacement_image, "jpeg")
            replacement_image.name = "replacement_bg.jpg"
            replacement_image.seek(0)
            data: dict[str, str] = {
                "name": "Test BG",  # Same name
                "_save": "Save",
                "original_upload": replacement_image,
            }
            response: HttpResponse = admin_client.post(  # type: ignore[assignment]
                url, data, format="multipart"
            )

        if response.status_code == 200:
            form = response.context_data.get("adminform")
            errors = form.form.errors if form else "No form errors found"
            pytest.fail(f"Form submission failed with errors: {errors}")
        assert response.status_code == 302
        assert mock_translate_task.call_count == 0


@pytest.mark.django_db
class TestAdminDebug:
    CHANGE_URL_NAME: str = "admin:astrophotography_astroimage_change"

    def test_admin_dynamic_mixin_debug(self, admin_client: Client) -> None:
        """Verify that the dynamic CSS link is injected and returns expected content."""
        image: AstroImage = AstroImageFactory()
        url: str = reverse(self.CHANGE_URL_NAME, args=[image.pk])

        response: HttpResponse = admin_client.get(url)  # type: ignore[assignment]
        content: str = response.content.decode("utf-8")

        # 1. Verify the link tag is present in the HTML
        assert (
            '<link href="/admin/dynamic-parler-fixes.css" media="all" rel="stylesheet">' in content
        )

        # 2. Verify the CSS endpoint itself returns the expected generated CSS
        css_url: str = reverse("translation:admin-dynamic-css")
        css_response: HttpResponse = admin_client.get(css_url)  # type: ignore[assignment]
        assert css_response.status_code == 200
        assert "Dynamic Parler CSS generated for default language" in css_response.content.decode(
            "utf-8"
        )

    def test_tabs_structure_multilang(self, admin_client: Client) -> None:
        """Create object with EN and PL translations and check tabs structure."""
        image: AstroImage = AstroImageFactory()
        image.set_current_language("pl")
        image.name = "Pl Name"
        image.save()

        url: str = reverse(self.CHANGE_URL_NAME, args=[image.pk]) + "?language=en"
        response: HttpResponse = admin_client.get(url)  # type: ignore[assignment]
        content: str = response.content.decode("utf-8")

        assert '<div class="parler-language-tabs">' in content


@pytest.mark.django_db
class TestMainPageLocationAdmin:
    CHANGE_URL_NAME: str = "admin:astrophotography_mainpagelocation_change"

    def test_country_trip_can_select_images_from_multiple_places(self, admin_client):
        response = admin_client.post(
            reverse("admin:astrophotography_place_add"),
            {"country": "ES", "name": "", "_save": "Save"},
        )
        assert response.status_code == 302
        country = Place.objects.get(country="ES")
        images = [
            AstroImageFactory(place=PlaceFactory(country="ES", name=name))
            for name in ("Castillo De Zafra", "Cabo de Gata", "Sierra Nevada")
        ]
        AstroImageFactory(place=PlaceFactory(country="PL"))
        data = {
            "place": country.pk,
            "highlight_name": "Spain trip",
            "adventure_date_0": "2026-06-01",
            "adventure_date_1": "2026-06-15",
            "images": [image.pk for image in images],
            "background_image": images[0].pk,
            "is_active": "on",
            "_save": "Save",
        }
        response = admin_client.post(reverse("admin:astrophotography_mainpagelocation_add"), data)
        assert response.status_code == 302
        trip = MainPageLocation.objects.get(place=country)
        change_url = reverse(self.CHANGE_URL_NAME, args=[trip.pk])
        response = admin_client.get(change_url)
        form = response.context["adminform"].form
        expected_ids = {image.pk for image in images}
        for field in ("images", "background_image"):
            assert set(form.fields[field].queryset.values_list("pk", flat=True)) == expected_ids
        response = admin_client.post(change_url, data)
        assert response.status_code == 302
        trip.refresh_from_db()
        assert set(trip.images.values_list("pk", flat=True)) == expected_ids
        assert trip.background_image_id == images[0].pk

    def test_admin_change_page_has_ui_enhancements(self, admin_client: Client) -> None:
        """
        Verify that the MainPageLocation change page includes the expandable CSS/JS
        and date range widgets.
        """
        location: MainPageLocation = MainPageLocationFactory()
        url: str = reverse(self.CHANGE_URL_NAME, args=[location.pk])

        response: HttpResponse = admin_client.get(url)  # type: ignore[assignment]
        assert response.status_code == 200

        content: str = response.content.decode("utf-8")

        # 1. Check for Expandable Inputs config
        assert "core/css/admin_expandable.css" in content
        assert "core/js/admin_expandable_fields.js" in content
        assert 'id="id_highlight_name"' in content
        assert 'id="id_highlight_title"' in content

        # 2. Check for Date Range Widget (Themed)
        assert "core/css/admin_date_clean.css" in content
        assert 'name="adventure_date_0"' in content
        assert 'name="adventure_date_1"' in content

        # Verify placeholders ("example" text) and types are correctly rendered
        assert 'placeholder="Start Date"' in content
        assert 'placeholder="End Date"' in content
        assert 'type="date"' in content
        assert 'onclick="this.showPicker()"' in content

        # 3. Verify Parler integration (tabs)
        assert '<div class="parler-language-tabs">' in content

    def test_adventure_date_uses_themed_range_widget(self, admin_user: User) -> None:
        """
        Verify that the adventure_date field in the MainPageLocationAdmin form
        uses the ThemedRangeWidget correctly.
        """
        factory = RequestFactory()
        request = factory.get("/")
        request.user = admin_user

        admin = MainPageLocationAdmin(MainPageLocation, site)
        form_class = admin.get_form(request)
        form = form_class()

        widget = form.fields["adventure_date"].widget
        assert isinstance(
            widget, ThemedRangeWidget
        ), f"Expected ThemedRangeWidget, got {type(widget)}"

        # Verify base_widget inside the range widget
        base_w = widget.widgets[0]
        assert base_w.input_type == "date"
        assert base_w.attrs.get("onclick") == "this.showPicker()"

    def test_save_model_triggers_translation_for_highlight_title(
        self,
        admin_client: Client,
        mock_translate_task: MagicMock,
        mock_get_available_languages: MagicMock,
    ) -> None:
        """
        Verify that saving a MainPageLocation with a highlight_title triggers the translation task.
        """
        place = PlaceFactory()
        # Reset mock after Place creation to ignore translate_place calls
        mock_translate_task.reset_mock()

        url = reverse("admin:astrophotography_mainpagelocation_add")
        data = {
            "place": place.pk,
            "highlight_name": "Original Name",
            "highlight_title": "Original Title",
            "adventure_date_0": "2025-01-01",
            "adventure_date_1": "2025-01-31",
            "is_active": "on",
            "_save": "Save",
        }

        # Global mock in conftest.py handles the return value for us now
        response: HttpResponse = admin_client.post(url, data)  # type: ignore[assignment]
        assert response.status_code == 302

        # Check if task was called with correct parameters
        assert mock_translate_task.called
        # Find the call for 'pl'
        pl_call = next(
            c
            for c in mock_translate_task.call_args_list
            if translation_apply_async_kwargs(c)["language_code"] == "pl"
        )
        pl_kwargs = translation_apply_async_kwargs(pl_call)
        assert pl_kwargs["method_name"] == "translate_main_page_location"
        assert pl_kwargs["model_name"] == "astrophotography.MainPageLocation"

    def test_admin_add_page_loads(self, admin_client: Client) -> None:
        """GET /admin/astrophotography/mainpagelocation/add/ must return 200."""
        url: str = reverse("admin:astrophotography_mainpagelocation_add")
        response: HttpResponse = admin_client.get(url)  # type: ignore[assignment]
        assert response.status_code == 200
        content: str = response.content.decode("utf-8")
        assert 'id="id_highlight_name"' in content

    def test_admin_add_creates_object(
        self,
        admin_client: Client,
        mock_translate_task: MagicMock,
        mock_get_available_languages: MagicMock,
    ) -> None:
        """
        Regression test: POST to add view must persist a new MainPageLocation row.

        This specifically guards against the Postgres sequence desync bug that
        produces IntegrityError 'duplicate key value violates unique constraint
        astrophotography_mainpagelocation_pkey' when a row was inserted with an
        explicit id that the sequence hasn't advanced past yet.
        """
        place: Place = PlaceFactory()
        mock_translate_task.reset_mock()

        url: str = reverse("admin:astrophotography_mainpagelocation_add")
        data: dict = {
            "place": place.pk,
            "highlight_name": "New Location",
            "adventure_date_0": "2025-01-01",
            "adventure_date_1": "2025-01-31",
            "is_active": "on",
            "_save": "Save",
        }

        response: HttpResponse = admin_client.post(url, data)  # type: ignore[assignment]

        # Must redirect (302) on successful creation, not show an error page.
        assert response.status_code == 302, (
            f"Expected 302 redirect after add, got {response.status_code}. "
            "Possible sequence desync or validation error."
        )

        assert MainPageLocation.objects.filter(
            translations__highlight_name="New Location"
        ).exists(), "MainPageLocation was not saved to the database."

    def test_admin_add_second_object_after_first(
        self,
        admin_client: Client,
        mock_translate_task: MagicMock,
        mock_get_available_languages: MagicMock,
    ) -> None:
        """
        Regression test: creating a second MainPageLocation must not raise a
        duplicate-key IntegrityError.  Reproduces the exact failure path: an
        existing row with id=N exists, then we try to add another row which
        Django should assign id=N+1 via the sequence.
        """
        place: Place = PlaceFactory()

        # First object — inserted via factory so it has a concrete id in the DB.
        existing: MainPageLocation = MainPageLocationFactory(place=place)
        mock_translate_task.reset_mock()

        url: str = reverse("admin:astrophotography_mainpagelocation_add")
        data: dict = {
            "place": place.pk,
            "highlight_name": "Second Location",
            "adventure_date_0": "2026-01-01",
            "adventure_date_1": "2026-01-31",
            "is_active": "on",
            "_save": "Save",
        }

        response: HttpResponse = admin_client.post(url, data)  # type: ignore[assignment]

        assert response.status_code == 302, (
            f"Adding a second MainPageLocation failed with status {response.status_code}. "
            f"Possible sequence desync (existing id={existing.pk})."
        )
        assert MainPageLocation.objects.count() == 2

    def test_admin_overlapping_date_range_validation(self, admin_client: Client) -> None:
        """
        Verify that the Admin form correctly handles overlapping date ranges.
        """
        place: Place = PlaceFactory()
        # Existing: 2026-05-01 to 2026-05-15
        MainPageLocationFactory(
            place=place, adventure_date=DateRange(date(2026, 5, 1), date(2026, 5, 15))
        )

        url: str = reverse("admin:astrophotography_mainpagelocation_add")
        # Overlapping: 2026-05-10 to 2026-05-20
        data: dict = {
            "place": place.pk,
            "highlight_name": "Overlapping location",
            "adventure_date_0": "2026-05-10",
            "adventure_date_1": "2026-05-20",
            "is_active": "on",
            "_save": "Save",
        }

        response: HttpResponse = admin_client.post(url, data)  # type: ignore[assignment]
        # Should stay on the same page (200 OK) with validation error
        assert response.status_code == 200
        assert "overlapping Date range already exists" in response.content.decode()


@pytest.mark.django_db
class TestTagAdmin:
    def test_admin_add_creates_object(self, admin_client: Client) -> None:
        url: str = reverse("admin:astrophotography_tag_add")
        data = {
            "name": "Milky Way",
        }
        response: HttpResponse = admin_client.post(url, data)  # type: ignore[assignment]
        if response.status_code == 200:
            form = response.context_data.get("adminform")
            errors = form.form.errors if form else "No form errors found"
            pytest.fail(f"Form submission failed with errors: {errors}")
        assert response.status_code == 302
        assert Tag.objects.filter(translations__name="Milky Way").exists()


@pytest.mark.django_db
class TestMeteorsMainPageConfigAdmin:
    def test_admin_add_creates_object(self, admin_client: Client) -> None:
        url: str = reverse("admin:astrophotography_meteorsmainpageconfig_add")
        data = {"bolid_chance": "10.5", "bolid_interval": "5"}
        response: HttpResponse = admin_client.post(url, data)  # type: ignore[assignment]
        if response.status_code == 200:
            form = response.context_data.get("adminform")
            errors = form.form.errors if form else "No form errors found"
            pytest.fail(f"Form submission failed with errors: {errors}")
        assert response.status_code == 302
        assert MeteorsMainPageConfig.objects.filter(bolid_chance=10.5).exists()
