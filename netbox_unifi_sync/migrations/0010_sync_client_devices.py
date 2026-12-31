from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("netbox_unifi_sync", "0009_unique_global_site_mapping")]

    operations = [
        migrations.AddField(
            model_name="globalsyncsettings",
            name="sync_client_devices",
            field=models.BooleanField(
                default=False,
                help_text="Create inventory records and network interfaces for discovered physical clients.",
            ),
        ),
    ]
