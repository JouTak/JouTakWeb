from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("integrations", "0003_externallinkattempt_encrypted_result_and_more"),
    ]

    # SocialAccount belongs to Allauth. Keep its model and migrations intact.
    operations = [
        migrations.RunSQL(
            "CREATE UNIQUE INDEX integrations_nextcloud_user_unique "
            "ON socialaccount_socialaccount (user_id) "
            "WHERE provider = 'nextcloud'",
            reverse_sql="DROP INDEX integrations_nextcloud_user_unique",
        ),
    ]
