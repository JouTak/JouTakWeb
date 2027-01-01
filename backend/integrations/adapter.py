from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.providers.base import Provider, ProviderAccount


class NextcloudDisplayProvider(Provider):
    """Support account serialization without enabling a login flow."""

    id = "nextcloud"
    name = "JouTak Cloud"
    uses_apps = False
    account_class = ProviderAccount


class IntegrationSocialAccountAdapter(DefaultSocialAccountAdapter):
    def get_provider(self, request, provider, client_id=None):
        if provider == "nextcloud":
            return NextcloudDisplayProvider(request)
        return super().get_provider(request, provider, client_id)
