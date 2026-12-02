"""Read-only HTTP inspection API. Loopback only; no network calls on startup."""

from roleradar.api.app import create_app

__all__ = ["create_app"]
