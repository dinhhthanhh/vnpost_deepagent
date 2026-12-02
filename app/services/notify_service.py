"""Dịch vụ quản lý bản nháp & gửi email HITL có chống gửi trùng (PostgreSQL / In-Memory)."""

import re
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.core.agent_config import Principal
from app.core.exceptions import NotifyServiceError

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

NOTIFY_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS email_drafts (
        draft_id TEXT PRIMARY KEY,
        idempotency_key TEXT UNIQUE NOT NULL,
        recipient TEXT NOT NULL,
        subject TEXT NOT NULL,
        body TEXT NOT NULL,
        created_by TEXT NOT NULL,
        tenant_id TEXT NOT NULL,
        status TEXT NOT NULL,
        rejected_by TEXT,
        reject_reason TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sent_emails (
        message_id TEXT PRIMARY KEY,
        draft_id TEXT NOT NULL REFERENCES email_drafts(draft_id),
        recipient TEXT NOT NULL,
        subject TEXT NOT NULL,
        body TEXT NOT NULL,
        approved_by TEXT NOT NULL,
        sent_at TEXT NOT NULL,
        status TEXT NOT NULL,
        idempotency_key TEXT UNIQUE NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS email_audit_logs (
        id BIGSERIAL PRIMARY KEY,
        timestamp TEXT NOT NULL,
        event TEXT NOT NULL,
        draft_id TEXT,
        message_id TEXT,
        actor TEXT NOT NULL
    )
    """,
)


class NotifyService:
    """Quản lý bản nháp email chờ duyệt HITL và gửi chính thức chống trùng khóa `idempotency_key`."""

    def __init__(self, pool: ConnectionPool | None = None) -> None:
        self._pool = pool
        self._drafts: dict[str, dict[str, Any]] = {}
        self._sent_by_key: dict[str, dict[str, Any]] = {}
        self.audit_logs: list[dict[str, Any]] = []
        if self._pool is not None:
            with self._pool.connection() as conn:
                for stmt in NOTIFY_SCHEMA_STATEMENTS:
                    conn.execute(stmt)

    def _get_draft(self, draft_id: str) -> dict[str, Any] | None:
        if self._pool is None:
            return self._drafts.get(draft_id)
        with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT draft_id, idempotency_key, recipient, subject, body, created_by, "
                "tenant_id, status, rejected_by, reject_reason FROM email_drafts "
                "WHERE draft_id = %s",
                (draft_id,),
            )
            return cur.fetchone()

    def _get_sent_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
        if self._pool is None:
            return self._sent_by_key.get(idempotency_key)
        with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                "SELECT message_id, draft_id, recipient, subject, body, approved_by, "
                "sent_at, status, idempotency_key FROM sent_emails WHERE idempotency_key = %s",
                (idempotency_key,),
            )
            return cur.fetchone()

    def create_draft(
        self,
        *,
        recipient: str,
        subject: str,
        body: str,
        principal: Principal,
    ) -> dict[str, Any]:
        """Khởi tạo bản nháp email cục bộ; chưa thực hiện hành động gửi."""
        clean_recipient = recipient.strip()
        if not EMAIL_RE.match(clean_recipient):
            raise NotifyServiceError(f"Địa chỉ email người nhận không hợp lệ: '{clean_recipient}'.")
        clean_subject = subject.strip() or "Báo cáo tổng hợp từ AI Research Assistant"
        clean_body = body.strip()
        if not clean_body:
            raise NotifyServiceError("Nội dung email không được để trống.")

        draft_id = f"DRAFT-MAIL-{uuid4().hex[:8].upper()}"
        draft = {
            "draft_id": draft_id,
            "idempotency_key": f"IDEM-{draft_id}",
            "recipient": clean_recipient,
            "subject": clean_subject,
            "body": clean_body,
            "created_by": principal.user_id,
            "tenant_id": principal.tenant_id,
            "status": "PENDING_APPROVAL",
        }
        if self._pool is None:
            self._drafts[draft_id] = draft
        else:
            with self._pool.connection() as conn:
                conn.execute(
                    "INSERT INTO email_drafts (draft_id, idempotency_key, recipient, subject, "
                    "body, created_by, tenant_id, status) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        draft["draft_id"],
                        draft["idempotency_key"],
                        draft["recipient"],
                        draft["subject"],
                        draft["body"],
                        draft["created_by"],
                        draft["tenant_id"],
                        draft["status"],
                    ),
                )
        self._record_audit("DRAFT_CREATED", draft_id=draft_id, actor=principal.user_id)
        return dict(draft)

    def reject_draft(
        self, *, draft_id: str, approver: Principal, reason: str = ""
    ) -> dict[str, Any]:
        """Từ chối bản nháp email và không thực hiện tác vụ gửi."""
        if not approver.can_approve_hitl:
            raise PermissionError("Người dùng hiện tại không có thẩm quyền duyệt hoặc hủy email.")
        draft = self._get_draft(draft_id)
        if draft is None:
            raise NotifyServiceError(f"Không tìm thấy bản nháp '{draft_id}'.")

        clean_reason = reason.strip() or "Từ chối gửi theo quyết định của người phê duyệt."
        draft["status"] = "REJECTED"
        draft["rejected_by"] = approver.user_id
        draft["reject_reason"] = clean_reason
        if self._pool is not None:
            with self._pool.connection() as conn:
                conn.execute(
                    "UPDATE email_drafts SET status = %s, rejected_by = %s, "
                    "reject_reason = %s WHERE draft_id = %s",
                    ("REJECTED", approver.user_id, clean_reason, draft_id),
                )
        self._record_audit("DRAFT_REJECTED", draft_id=draft_id, actor=approver.user_id)
        return dict(draft)

    def send_email(
        self,
        *,
        draft: dict[str, Any],
        approver: Principal,
        idempotency_key: str,
        edited_recipient: str | None = None,
        edited_subject: str | None = None,
        edited_body: str | None = None,
    ) -> dict[str, Any]:
        """Kiểm tra thẩm quyền duyệt, áp dụng chỉnh sửa (nếu có) và ghi nhận gửi chống trùng."""
        if not approver.can_approve_hitl:
            raise PermissionError(
                "Chỉ nhân viên vận hành hoặc quản lý mới được phép phê duyệt gửi email."
            )
        if not idempotency_key.strip():
            raise NotifyServiceError("Thiếu khóa chống gửi trùng khi gửi email.")

        existing = self._get_sent_by_key(idempotency_key)
        if existing is not None:
            return {**existing, "idempotent_replay": True}

        draft_id = str(draft.get("draft_id", ""))
        stored_draft = self._get_draft(draft_id) or draft
        if stored_draft.get("status") == "REJECTED":
            raise NotifyServiceError(f"Bản nháp '{draft_id}' đã bị từ chối trước đó.")

        recipient = (edited_recipient or stored_draft.get("recipient", "")).strip()
        if not EMAIL_RE.match(recipient):
            raise NotifyServiceError(f"Địa chỉ email người nhận không hợp lệ: '{recipient}'.")
        subject = (edited_subject or stored_draft.get("subject", "")).strip()
        body = (edited_body or stored_draft.get("body", "")).strip()
        if not body:
            raise NotifyServiceError("Nội dung email sau chỉnh sửa không được để trống.")

        record = {
            "message_id": f"MSG-{draft_id.removeprefix('DRAFT-MAIL-')}",
            "draft_id": draft_id,
            "recipient": recipient,
            "subject": subject,
            "body": body,
            "approved_by": approver.user_id,
            "sent_at": datetime.now(UTC).isoformat(),
            "status": "SENT",
            "idempotency_key": idempotency_key,
            "idempotent_replay": False,
        }
        if self._pool is None:
            stored_draft["status"] = "SENT"
            stored_draft["recipient"] = recipient
            stored_draft["subject"] = subject
            stored_draft["body"] = body
            self._sent_by_key[idempotency_key] = record
        else:
            with self._pool.connection() as conn:
                conn.execute(
                    "UPDATE email_drafts SET status = %s, recipient = %s, subject = %s, "
                    "body = %s WHERE draft_id = %s",
                    ("SENT", recipient, subject, body, draft_id),
                )
                conn.execute(
                    "INSERT INTO sent_emails (message_id, draft_id, recipient, subject, body, "
                    "approved_by, sent_at, status, idempotency_key) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (idempotency_key) DO NOTHING",
                    (
                        record["message_id"],
                        record["draft_id"],
                        record["recipient"],
                        record["subject"],
                        record["body"],
                        record["approved_by"],
                        record["sent_at"],
                        record["status"],
                        record["idempotency_key"],
                    ),
                )
        self._record_audit(
            "EMAIL_SENT",
            draft_id=draft_id,
            actor=approver.user_id,
            message_id=record["message_id"],
        )
        return dict(record)

    def _record_audit(self, event: str, **details: Any) -> None:
        entry = {"timestamp": datetime.now(UTC).isoformat(), "event": event, **details}
        if self._pool is None:
            self.audit_logs.append(entry)
            return
        with self._pool.connection() as conn:
            conn.execute(
                "INSERT INTO email_audit_logs (timestamp, event, draft_id, message_id, actor) "
                "VALUES (%s, %s, %s, %s, %s)",
                (
                    entry["timestamp"],
                    event,
                    details.get("draft_id"),
                    details.get("message_id"),
                    str(details.get("actor", "")),
                ),
            )
