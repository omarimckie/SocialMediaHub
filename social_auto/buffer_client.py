from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import requests

from social_auto.retry_http import post_json_with_retry


@dataclass(frozen=True)
class BufferClient:
    api_key: str

    def gql(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
        *,
        max_attempts: int = 15,
        max_sleep_seconds: float = 120.0,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"query": query}
        if variables is not None:
            payload["variables"] = variables
        resp = post_json_with_retry(
            "https://api.buffer.com",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json_body=payload,
            timeout=120,
            max_attempts=max_attempts,
            max_sleep_seconds=max_sleep_seconds,
            log_label="Buffer API",
        )
        if resp.status_code >= 400:
            snippet = (resp.text or "")[:4000]
            try:
                parsed = resp.json()
            except ValueError:
                parsed = None
            raise RuntimeError(
                f"Buffer API HTTP {resp.status_code} ({resp.reason or 'error'}): "
                f"{parsed if parsed is not None else snippet}"
            )
        try:
            body = resp.json()
        except ValueError as exc:
            raise RuntimeError(
                f"Buffer API returned non-JSON HTTP {resp.status_code}: {(resp.text or '')[:800]}"
            ) from exc
        if body.get("errors"):
            raise RuntimeError(str(body["errors"]))
        if "data" not in body:
            raise RuntimeError(f"Unexpected Buffer response: {body}")
        return body["data"]

    def ping(self, *, max_attempts: int = 2, max_sleep_seconds: float = 5.0) -> dict[str, Any]:
        """Lightweight auth/connectivity check without channel listing."""
        q = """
        query Ping {
          account {
            id
            organizations { id name }
          }
        }
        """
        data = self.gql(q, max_attempts=max_attempts, max_sleep_seconds=max_sleep_seconds)
        acct = data.get("account") or {}
        orgs = acct.get("organizations") or []
        return {
            "account_id": str(acct.get("id") or "").strip(),
            "organizations_count": len(orgs),
        }

    def list_organizations(self) -> list[dict[str, Any]]:
        q = """
        query Orgs {
          account {
            organizations { id name }
          }
        }
        """
        data = self.gql(q)
        return list(data["account"]["organizations"] or [])

    def list_channels(self, organization_id: str) -> list[dict[str, Any]]:
        q = """
        query Chans($org: OrganizationId!) {
          channels(input: { organizationId: $org }) {
            id
            name
            service
          }
        }
        """
        data = self.gql(q, {"org": organization_id})
        return list(data["channels"] or [])

    def pinterest_boards(self, channel_id: str) -> list[str]:
        q = """
        query PinBoards($id: ChannelId!) {
          channel(input: { id: $id }) {
            metadata {
              ... on PinterestMetadata {
                boards { serviceId }
              }
            }
          }
        }
        """
        data = self.gql(q, {"id": channel_id})
        ch = data.get("channel") or {}
        meta = ch.get("metadata") or {}
        boards = meta.get("boards") or []
        return [str(b["serviceId"]) for b in boards if b.get("serviceId")]

    def create_post(self, input_obj: dict[str, Any]) -> dict[str, Any]:
        q = """
        mutation CreatePost($input: CreatePostInput!) {
          createPost(input: $input) {
            ... on PostActionSuccess {
              post { id text dueAt status }
            }
            ... on MutationError { message }
          }
        }
        """
        data = self.gql(q, {"input": input_obj})
        return data["createPost"]

    def fetch_post(self, post_id: str) -> dict[str, Any]:
        q = """
        query OnePost($id: PostId!) {
          post(input: { id: $id }) {
            id
            status
            dueAt
            sentAt
            text
            externalLink
            channelService
          }
        }
        """
        data = self.gql(q, {"id": post_id})
        return data["post"]
