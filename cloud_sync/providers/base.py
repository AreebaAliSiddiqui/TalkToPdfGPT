from dataclasses import dataclass
from typing import Optional


class ProviderError(RuntimeError):
    retryable = False

    def __init__(self, message, retryable=None):
        super().__init__(message)
        if retryable is not None:
            self.retryable = bool(retryable)


class ProviderAuthError(ProviderError):
    pass


class ProviderPermissionError(ProviderError):
    pass


class ProviderNotFoundError(ProviderError):
    pass


class ProviderConfigurationError(ProviderError):
    pass


@dataclass
class ProviderTokens:
    access_token: str
    refresh_token: Optional[str]
    expires_at: object
    scopes: Optional[str] = None
    account_label: Optional[str] = None
    provider_account_id: Optional[str] = None


@dataclass
class RemoteFolder:
    id: str
    name: str


@dataclass
class RemoteFile:
    id: str
    name: str
    mime_type: str
    modified_time: Optional[str] = None
    size: Optional[int] = None
    md5: Optional[str] = None
    revision: Optional[str] = None
    content_hash: Optional[str] = None
    path: Optional[str] = None

    @property
    def version(self):
        if self.revision:
            return f"rev:{self.revision}"
        if self.md5:
            return f"md5:{self.md5}"
        if self.content_hash:
            return f"content_hash:{self.content_hash}"
        return f"modified:{self.modified_time or ''}:{self.size if self.size is not None else ''}"


class CloudProvider:
    name = ""
    label = ""
    item_label = "folders"
    item_label_singular = "folder"
    help_text = ""

    @classmethod
    def is_configured(cls):
        raise NotImplementedError

    @classmethod
    def missing_configuration(cls):
        return []

    def authorization_url(self, state, redirect_uri):
        raise NotImplementedError

    def exchange_code(self, code, redirect_uri):
        raise NotImplementedError

    def get_account_email(self, access_token):
        return None

    def refresh_access_token(self, refresh_token):
        raise NotImplementedError

    def revoke(self, access_token=None, refresh_token=None):
        return None

    def list_folders(self, access_token):
        raise NotImplementedError

    def list_pdf_files(self, access_token, folder_id):
        raise NotImplementedError

    def download_file(self, access_token, file_id, destination):
        raise NotImplementedError


def get_provider(name):
    from cloud_sync.providers.dropbox import DropboxProvider
    from cloud_sync.providers.google_drive import GoogleDriveProvider
    from cloud_sync.providers.notion import NotionProvider

    providers = {
        GoogleDriveProvider.name: GoogleDriveProvider,
        DropboxProvider.name: DropboxProvider,
        NotionProvider.name: NotionProvider,
    }
    provider_cls = providers.get(name)
    if provider_cls is None:
        raise ProviderNotFoundError("Unsupported cloud provider.")
    return provider_cls()


def list_providers():
    from cloud_sync.providers.dropbox import DropboxProvider
    from cloud_sync.providers.google_drive import GoogleDriveProvider
    from cloud_sync.providers.notion import NotionProvider

    providers = []
    for provider in (GoogleDriveProvider, DropboxProvider, NotionProvider):
        help_text = provider.help_text or (
            f"Import PDFs from a {provider.label} {provider.item_label_singular}. "
            "Sync only reads PDFs you select; it never edits or deletes cloud files."
        )
        providers.append({
            "name": provider.name,
            "label": provider.label,
            "configured": provider.is_configured(),
            "missing_configuration": provider.missing_configuration(),
            "item_label": provider.item_label,
            "item_label_singular": provider.item_label_singular,
            "help_text": help_text,
        })
    return providers
