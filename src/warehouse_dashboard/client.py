"""Dashboard HTTP client. No dependency on the solver, database or filesystem."""
import io
import os
import secrets
from dataclasses import dataclass
from urllib.parse import quote

import pandas as pd
import requests


class APIError(RuntimeError):
    pass


def operator_enabled(password, key):
    return len(password) >= 12 and bool(key)


def check_password(candidate, password, key):
    return operator_enabled(password, key) and secrets.compare_digest(
        candidate.encode(), password.encode())


class Client:

    def __init__(self, base=None, key=None):
        self.base = (base or os.getenv("WAREHOUSE_API_URL",
                                       "http://127.0.0.1:8000")).rstrip("/")
        self.public = os.getenv("WAREHOUSE_DASHBOARD_MODE",
                                "private").lower() == "public"
        self.key = "" if self.public else (
            os.getenv("WAREHOUSE_API_KEY", "") if key is None else key)

    def request(self,
                path,
                method="GET",
                payload=None,
                protected=False,
                raw=False):
        if self.public:
            # Allow only the GET catalog endpoints used by the public UI.
            if protected or method.upper() != "GET" or not (
                    path == "/api/v1/scenarios" or path == "/api/v1/references"
                    or path.startswith("/api/v1/references/")):
                raise APIError(
                    "Public demo supports read-only reference data only.")
        headers = {"X-API-Key": self.key} if protected and self.key else {}
        try:
            response = requests.request(method,
                                        self.base + path,
                                        headers=headers,
                                        json=payload,
                                        timeout=(3, 20),
                                        allow_redirects=False)
        except requests.RequestException as e:
            raise APIError(
                "Backend unavailable. Check the API service and try again."
            ) from e
        if not response.ok or 300 <= response.status_code < 400:
            try:
                detail = response.json().get("detail", "Request rejected")
            except (ValueError, AttributeError):
                detail = "Request rejected"
            raise APIError(f"API {response.status_code}: {detail}")
        return response.content if raw else response.json()

    def references(self):
        return self.request("/api/v1/references")

    def scenarios(self):
        return self.request("/api/v1/scenarios")

    def jobs(self, limit=100, offset=0):
        return self.request(f"/api/v1/jobs?limit={limit}&offset={offset}",
                            protected=True)

    def job(self, id):
        return self.request(f"/api/v1/jobs/{quote(id,safe='')}",
                            protected=True)

    def submit(self, name, config):
        return self.request("/api/v1/jobs", "POST", {
            "name": name,
            "config": config
        }, True)

    def cancel(self, id):
        return self.request(f"/api/v1/jobs/{quote(id,safe='')}/cancel",
                            "POST",
                            protected=True)

    def events(self, id):
        return self.request(f"/api/v1/jobs/{quote(id,safe='')}/events",
                            protected=True)

    def progress(self, id):
        return self.request(f"/api/v1/jobs/{quote(id,safe='')}/progress",
                            protected=True)

    def files(self, id):
        return self.request(f"/api/v1/jobs/{quote(id,safe='')}/files",
                            protected=True)

    def file(self, kind, id, filename):
        if kind not in ("reference", "job"):
            raise ValueError("Invalid dataset kind")
        endpoint = "references" if kind == "reference" else "jobs"
        return self.request(
            f"/api/v1/{endpoint}/{quote(id,safe='')}/files/{quote(filename,safe='')}",
            protected=kind == "job",
            raw=True)


@dataclass(frozen=True)
class Dataset:
    client: Client
    kind: str
    id: str
    name: str
    config: dict
    files: tuple

    def bytes(self, filename):
        if filename not in self.files:
            raise ValueError("File not in experiment")
        return self.client.file(self.kind, self.id, filename)

    def table(self, filename):
        if filename not in self.files: return None
        try:
            return pd.read_csv(io.BytesIO(self.bytes(filename)))
        except pd.errors.EmptyDataError:
            return pd.DataFrame()


@dataclass(frozen=True)
class MemoryDataset:
    """In-memory Dataset adapter for guest results (same interface as Dataset)."""
    id: str
    name: str
    config: dict
    tables: dict
    kind: str = "guest"

    @property
    def files(self):
        return tuple(sorted(self.tables))

    def table(self, filename):
        return self.tables.get(filename)

    def bytes(self, filename):
        if filename not in self.tables:
            raise ValueError("File not in experiment")
        return self.tables[filename].to_csv(index=False).encode("utf-8")
