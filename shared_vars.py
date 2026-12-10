import io
import mimetypes
from typing import Any

import discord
import gspread
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaInMemoryUpload, MediaIoBaseDownload

intents = discord.Intents.default()
intents.members = True
intents.messages = True
intents.message_content = True
intents.guilds = True


scope = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/drive",
]


def _normalize_parents(parents: list[Any]) -> list[str]:
    return [p["id"] if isinstance(p, dict) else p for p in parents]


class DriveFile(dict[str, Any]):
    """Minimal PyDrive2-compatible file wrapper backed by googleapiclient Drive v3."""

    def __init__(self, service: Any, metadata: dict[str, Any] | None = None):
        super().__init__(metadata or {})
        self._service = service
        self._content_file: str | None = None
        self._content_bytes: bytes | None = None

    def get(self, key: str, default: Any = None) -> Any:
        if key not in self and key in ("title", "name") and "id" in self:
            meta = (
                self._service.files()
                .get(fileId=self["id"], fields="id, name")
                .execute()
            )
            if "name" in meta:
                self["name"] = meta["name"]
                self["title"] = meta["name"]
        return super().get(key, default)

    def SetContentFile(self, filename: str) -> None:
        self._content_file = filename
        self._content_bytes = None

    def SetContentString(self, content: str) -> None:
        self._content_bytes = content.encode("utf-8")
        self._content_file = None

    def _download_bytes(self) -> bytes:
        file_id = self["id"]
        request = self._service.files().get_media(fileId=file_id)
        buf = io.BytesIO()
        downloader = MediaIoBaseDownload(buf, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return buf.getvalue()

    def GetContentString(self) -> str:
        return self._download_bytes().decode("utf-8")

    def GetContentFile(self, filename: str) -> None:
        request = self._service.files().get_media(fileId=self["id"])
        with open(filename, "wb") as fh:
            downloader = MediaIoBaseDownload(fh, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()

    def Upload(self) -> None:
        media: MediaFileUpload | MediaInMemoryUpload | None = None
        if self._content_file is not None:
            mimetype, _ = mimetypes.guess_type(self._content_file)
            media = MediaFileUpload(
                self._content_file,
                mimetype=mimetype or "application/octet-stream",
                resumable=True,
            )
        elif self._content_bytes is not None:
            media = MediaInMemoryUpload(
                self._content_bytes,
                mimetype="text/plain",
                resumable=False,
            )

        file_id = super().get("id")
        if file_id:
            body: dict[str, Any] = {}
            if "title" in self or "name" in self:
                body["name"] = self.get("name") or self.get("title")
            result = (
                self._service.files()
                .update(fileId=file_id, body=body, media_body=media, fields="id, name")
                .execute()
            )
        else:
            body = {}
            if "title" in self or "name" in self:
                body["name"] = self.get("name") or self.get("title")
            if "parents" in self:
                body["parents"] = _normalize_parents(self["parents"])
            result = (
                self._service.files()
                .create(body=body, media_body=media, fields="id, name")
                .execute()
            )
        if "id" in result:
            self["id"] = result["id"]
        if "name" in result:
            self["name"] = result["name"]
            self["title"] = result["name"]


class _DriveFileList:
    def __init__(self, service: Any, params: dict[str, Any]):
        self._service = service
        self._params = params

    def GetList(self) -> list[DriveFile]:
        results: list[DriveFile] = []
        page_token: str | None = None
        while True:
            resp = (
                self._service.files()
                .list(
                    q=self._params.get("q"),
                    pageSize=self._params.get("maxResults", 1000),
                    pageToken=page_token,
                    fields="nextPageToken, files(id, name, size, createdTime, shared)",
                )
                .execute()
            )
            for item in resp.get("files", []):
                mapped = {
                    "id": item.get("id"),
                    "name": item.get("name"),
                    "title": item.get("name"),
                    "fileSize": item.get("size", "0"),
                    "createdDate": item.get("createdTime"),
                    "shared": item.get("shared", False),
                }
                results.append(DriveFile(self._service, mapped))
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return results


class DriveClient:
    """Minimal PyDrive2 GoogleDrive compatibility wrapper over Drive v3."""

    def __init__(self, service: Any):
        self._service = service

    def CreateFile(self, metadata: dict[str, Any] | None = None) -> DriveFile:
        return DriveFile(self._service, metadata)

    def ListFile(self, param: dict[str, Any]) -> _DriveFileList:
        return _DriveFileList(self._service, param)

    def GetAbout(self) -> dict[str, Any]:
        return self._service.about().get(fields="*").execute()


creds = Credentials.from_service_account_file(
    "./bot_secrets/client_secrets.json",
    scopes=scope,
)
_drive_service = build("drive", "v3", credentials=creds)
drive = DriveClient(_drive_service)

googleClient = gspread.authorize(creds)  # type: ignore


# https://lh3.googleusercontent.com/d/1IZl1kGl0ajV4I7UY5DbQSL2yaF_i_uka
