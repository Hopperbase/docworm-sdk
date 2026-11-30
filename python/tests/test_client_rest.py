"""Characterization tests for the REST half of docworm.client.

client.py calls the module-level httpx.get/post/put/patch/delete functions
directly (there is no injectable transport on DocWorm), so these tests
monkeypatch those functions to route every call through an
httpx.MockTransport. Real httpx Request/Response objects are still used, so
headers, multipart bodies, query strings, raise_for_status() and error types
are exactly what the SDK sees in production.
"""

import json

import httpx
import pytest

from docworm.client import DocWorm
from docworm.models import DocumentStatus, Folder, Project, UploadResponse, UsageInfo


# ---------------------------------------------------------------------------
# transport helper
# ---------------------------------------------------------------------------


def mock_http(monkeypatch, responder):
    """Route module-level httpx verbs through a MockTransport.

    Returns the list of requests seen, in order.
    """
    recorded = []

    def handler(request):
        recorded.append(request)
        return responder(request)

    transport = httpx.MockTransport(handler)

    def send(method, url, **kwargs):
        with httpx.Client(transport=transport) as http_client:
            return http_client.request(method, url, **kwargs)

    monkeypatch.setattr(
        httpx, "request", lambda method, url, **kw: send(method, url, **kw)
    )
    for verb in ("get", "post", "put", "patch", "delete"):
        monkeypatch.setattr(
            httpx,
            verb,
            lambda url, _v=verb.upper(), **kw: send(_v, url, **kw),
        )
    return recorded


def json_response(payload, status_code=200):
    return httpx.Response(status_code, json=payload)


def assert_auth_only(request, key="test-key"):
    headers = {name.lower(): value for name, value in request.headers.items()}
    assert headers["authorization"] == f"Bearer {key}"
    credential_like = {
        "x-api-key",
        "api-key",
        "x-auth-token",
        "cookie",
        "proxy-authorization",
    }
    assert credential_like.isdisjoint(headers)


# ---------------------------------------------------------------------------
# verb + path
# ---------------------------------------------------------------------------


def test_upload_posts_multipart_to_v1_upload(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "status": "uploaded",
                "file_id": "file-1",
                "filename": "report.pdf",
                "gcs_raw_path": "gs://bucket/report.pdf",
            }
        ),
    )

    result = client.upload(b"%PDF-1.4 body", filename="report.pdf")

    request = recorded[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/upload"
    assert request.headers["content-type"].startswith("multipart/form-data")
    assert b'name="file"; filename="report.pdf"' in request.content
    assert b"%PDF-1.4 body" in request.content
    assert isinstance(result, UploadResponse)
    assert (result.status, result.file_id, result.filename) == (
        "uploaded",
        "file-1",
        "report.pdf",
    )
    assert result.gcs_raw_path == "gs://bucket/report.pdf"


def test_index_sends_file_id_as_query_param(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "status": "queued",
                "file_id": "file-1",
                "filename": "report.pdf",
                "total_pages": 3,
            }
        ),
    )

    result = client.index("file-1")

    request = recorded[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/index"
    assert request.url.params.get("file_id") == "file-1"
    # No optional scoping fields -> no form body and no content-type.
    headers = {name.lower(): value for name, value in request.headers.items()}
    assert "content-type" not in headers
    assert request.content == b""
    assert (result.status, result.file_id, result.filename) == (
        "queued",
        "file-1",
        "report.pdf",
    )
    assert result.total_pages == 3


def test_index_sends_scoping_fields_as_form_data(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "status": "queued",
                "file_id": "file-1",
                "filename": "report.pdf",
                "total_pages": 3,
            }
        ),
    )

    client.index("file-1", project_id="proj-1", chat_id="chat-1")

    request = recorded[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/index"
    assert request.url.params.get("file_id") == "file-1"
    assert request.headers["content-type"].startswith(
        "application/x-www-form-urlencoded"
    )
    body = request.content.decode()
    assert "project_id=proj-1" in body
    assert "chat_id=chat-1" in body
    assert "file_id" not in body


def test_get_document_status_uses_get_and_parses_camel_case(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "fileId": "file-1",
                "status": "processing",
                "ready": False,
                "filename": "report.pdf",
                "totalPages": 10,
                "processedPages": 4,
                "progressPct": 40.0,
                "error": None,
                "createdAt": "2026-01-01T00:00:00Z",
                "completedAt": None,
                "treeVersion": "v3",
            }
        ),
    )

    status = client.get_document_status("file-1")

    request = recorded[0]
    assert request.method == "GET"
    assert request.url.path == "/v1/documents/file-1/status"
    assert isinstance(status, DocumentStatus)
    assert status.file_id == "file-1"
    assert status.status == "processing"
    assert status.ready is False
    assert (status.total_pages, status.processed_pages) == (10, 4)
    assert status.progress_pct == 40.0
    assert status.created_at == "2026-01-01T00:00:00Z"
    assert status.completed_at is None
    assert status.tree_version == "v3"


def test_create_chat_posts_to_v1_chats(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {"id": "chat-1", "display_name": "Demo", "created_at": "2026-01-01"}
        ),
    )

    info = client.create_chat("chat-1", title="T", display_name="Demo", model="m")

    request = recorded[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/chats"
    assert json.loads(request.content) == {
        "chatId": "chat-1",
        "title": "T",
        "display_name": "Demo",
        "model": "m",
    }
    assert info.id == "chat-1"
    assert info.chat_id == "chat-1"
    assert info.display_name == "Demo"
    assert info.created_at == "2026-01-01"


def test_list_chats_gets_v1_chats(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response({"chats": [{"id": "chat-1"}]}),
    )

    chats = client.list_chats()

    assert recorded[0].method == "GET"
    assert recorded[0].url.path == "/v1/chats"
    assert chats == [{"id": "chat-1"}]


def test_register_chat_file_requires_file_id(monkeypatch, client):
    mock_http(
        monkeypatch,
        lambda request: json_response({"fileId": "file-1", "id": "chat-file-1"}),
    )

    with pytest.raises(TypeError):
        client.register_chat_file("report.pdf", "gs://bucket/report.pdf", "chat-1")


def test_register_chat_file_always_sends_file_id(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response({"fileId": "file-1", "id": "chat-file-1"}),
    )

    result = client.register_chat_file(
        "report.pdf", "gs://bucket/report.pdf", "chat-1", "file-1"
    )

    request = recorded[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/chat-files"
    body = json.loads(request.content)
    assert body["fileId"] == "file-1"
    assert (body["name"], body["gcsPath"], body["chatId"]) == (
        "report.pdf",
        "gs://bucket/report.pdf",
        "chat-1",
    )
    assert result == {"fileId": "file-1", "id": "chat-file-1"}


def test_attach_documents_posts_file_ids(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response({"chat_id": "chat-1", "attachments": []}),
    )

    result = client.attach_documents("chat-1", ["file-1", "file-2"])

    request = recorded[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/chats/chat-1/attach"
    assert json.loads(request.content) == {"file_ids": ["file-1", "file-2"]}
    assert result == {"chat_id": "chat-1", "attachments": []}


def test_get_messages_sends_query_params(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "messages": [
                    {
                        "msg_id": "msg-1",
                        "role": "assistant",
                        "content": "hello",
                        "usage": {
                            "prompt_tokens": 2,
                            "completion_tokens": 3,
                            "total_tokens": 5,
                        },
                        "citations": [{"node_id": "n1", "fileId": "file-1"}],
                    }
                ],
                "has_more": True,
            }
        ),
    )

    result = client.get_messages(
        "chat-1",
        limit=25,
        parent_limit=5,
        before="2026-01-01",
        before_id="msg-0",
    )

    request = recorded[0]
    assert request.method == "GET"
    assert request.url.path == "/v1/chats/chat-1/messages"
    assert request.url.params.get("limit") == "25"
    assert request.url.params.get("parent_limit") == "5"
    assert request.url.params.get("before") == "2026-01-01"
    assert request.url.params.get("before_id") == "msg-0"

    assert result["has_more"] is True
    message = result["messages"][0]
    assert message.msg_id == "msg-1"
    assert message.content == "hello"
    assert message.usage.prompt_tokens == 2
    assert message.citations[0].node_id == "n1"
    assert message.citations[0].file_id == "file-1"


def test_delete_file_uses_delete_on_v1_files(monkeypatch, client):
    recorded = mock_http(
        monkeypatch, lambda request: json_response({"status": "deleted"})
    )

    result = client.delete_file("file-1")

    assert recorded[0].method == "DELETE"
    assert recorded[0].url.path == "/v1/files/file-1"
    assert result == {"status": "deleted"}


def test_query_posts_body_fields_and_parses_response(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "answer": "the answer",
                "citations": [
                    {
                        "node_id": "n1",
                        "title": "Section",
                        "start_page": 2,
                        "end_page": 3,
                        "filename": "report.pdf",
                        "fileId": "file-1",
                    }
                ],
                "reasoning_traces": ["step one"],
                "sub_questions": ["which?"],
                "nodes_retrieved": 4,
                "iterations": 2,
            }
        ),
    )

    result = client.query(
        "what is it?",
        file_id="file-1",
        file_ids=["file-1", "file-2"],
        include_images=True,
        inline_images=True,
        session_id="sess-1",
        message_id="msg-1",
        root_collection="root",
    )

    request = recorded[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/query"
    assert json.loads(request.content) == {
        "query": "what is it?",
        "file_id": "file-1",
        "file_ids": ["file-1", "file-2"],
        "includeImages": True,
        "inlineImages": True,
        "sessionId": "sess-1",
        "messageId": "msg-1",
        "rootCollection": "root",
    }
    assert result.answer == "the answer"
    assert result.citations[0].file_id == "file-1"
    assert result.reasoning_traces == ["step one"]
    assert result.sub_questions == ["which?"]
    assert result.nodes_retrieved == 4
    assert result.iterations == 2


# ---------------------------------------------------------------------------
# auth
# ---------------------------------------------------------------------------


def test_every_request_carries_only_the_bearer_header(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "file_id": "file-1",
                "status": "processing",
                "ready": False,
                "chats": [],
                "documents": [],
            }
        ),
    )

    client.list_documents()
    client.get_document_status("file-1")
    client.list_chats()
    client.upload(b"body", filename="report.pdf")
    client.delete_file("file-1")

    assert len(recorded) == 5
    for request in recorded:
        assert_auth_only(request)


def test_api_key_client_sends_x_api_key_and_no_bearer(monkeypatch):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response({"documents": [], "chats": []}),
    )
    api_key_client = DocWorm(
        api_key="dw_live_test", base_url="https://api.example.test"
    )

    api_key_client.list_documents()
    api_key_client.list_chats()

    assert len(recorded) == 2
    for request in recorded:
        headers = {name.lower(): value for name, value in request.headers.items()}
        assert headers["x-api-key"] == "dw_live_test"
        assert "authorization" not in headers


def test_plain_token_client_sends_bearer_and_no_x_api_key(monkeypatch):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response({"documents": [], "chats": []}),
    )
    token_client = DocWorm(
        api_key="firebase-token", base_url="https://api.example.test"
    )

    token_client.list_documents()
    token_client.list_chats()

    assert len(recorded) == 2
    for request in recorded:
        headers = {name.lower(): value for name, value in request.headers.items()}
        assert headers["authorization"] == "Bearer firebase-token"
        assert "x-api-key" not in headers


# ---------------------------------------------------------------------------
# error handling
# ---------------------------------------------------------------------------


def test_4xx_response_raises_httpx_http_status_error(monkeypatch, client):
    mock_http(
        monkeypatch,
        lambda request: httpx.Response(403, text="forbidden"),
    )

    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        client.get_document_status("file-1")

    assert excinfo.value.response.status_code == 403


# ---------------------------------------------------------------------------
# wait_for_indexing
# ---------------------------------------------------------------------------


def _status_responder(statuses):
    calls = {"n": 0}

    def responder(request):
        index = min(calls["n"], len(statuses) - 1)
        calls["n"] += 1
        return json_response(statuses[index])

    return responder


@pytest.mark.parametrize(
    "status",
    [
        {"fileId": "file-1", "status": "processing", "ready": True},
        {"fileId": "file-1", "status": "ready", "ready": False},
        {"fileId": "file-1", "status": "completed", "ready": False},
        {"fileId": "file-1", "status": "indexed", "ready": False},
    ],
)
def test_wait_for_indexing_returns_on_terminal_success(
    monkeypatch, client, status
):
    recorded = mock_http(monkeypatch, _status_responder([status]))

    result = client.wait_for_indexing("file-1", timeout=5, poll_interval=0)

    assert result.file_id == "file-1"
    assert result.status == status["status"]
    assert len(recorded) == 1


def test_wait_for_indexing_polls_until_ready(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        _status_responder(
            [
                {"fileId": "file-1", "status": "processing", "ready": False},
                {"fileId": "file-1", "status": "processing", "ready": False},
                {"fileId": "file-1", "status": "ready", "ready": True},
            ]
        ),
    )

    result = client.wait_for_indexing("file-1", timeout=5, poll_interval=0)

    assert result.ready is True
    assert len(recorded) == 3


@pytest.mark.parametrize("status", ["error", "failed", "cancelled"])
def test_wait_for_indexing_raises_runtime_error_on_failure(
    monkeypatch, client, status
):
    mock_http(
        monkeypatch,
        _status_responder(
            [{"fileId": "file-1", "status": status, "error": "boom"}]
        ),
    )

    with pytest.raises(RuntimeError) as excinfo:
        client.wait_for_indexing("file-1", timeout=5, poll_interval=0)

    assert str(excinfo.value) == f"Indexing {status}: boom"


def test_wait_for_indexing_raises_timeout_error(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        _status_responder(
            [{"fileId": "file-1", "status": "processing", "ready": False}]
        ),
    )

    with pytest.raises(TimeoutError):
        client.wait_for_indexing("file-1", timeout=-1, poll_interval=0)

    assert recorded == []


# ---------------------------------------------------------------------------
# usage token field names
# ---------------------------------------------------------------------------


def test_usage_maps_backend_and_legacy_keys():
    backend = DocWorm._map_ws_event(
        "done",
        {
            "msg_id": "msg-1",
            "usage": {
                "input_tokens": 11,
                "output_tokens": 7,
                "calls": 3,
                "thinking_tokens": 5,
            },
        },
    )

    assert backend.type == "done"
    assert backend.usage == UsageInfo(
        prompt_tokens=11,
        completion_tokens=7,
        total_tokens=18,
        calls=3,
        thinking_tokens=5,
    )

    legacy = DocWorm._map_ws_event(
        "done",
        {
            "msg_id": "msg-1",
            "usage": {
                "prompt_tokens": 2,
                "completion_tokens": 3,
                "total_tokens": 99,
            },
        },
    )

    assert legacy.usage is not None
    assert legacy.usage.prompt_tokens == 2
    assert legacy.usage.completion_tokens == 3
    assert legacy.usage.total_tokens == 99
    assert legacy.usage.calls == 0
    assert legacy.usage.thinking_tokens == 0

    for empty in ({}, None):
        event = DocWorm._map_ws_event(
            "done", {"msg_id": "msg-1", "usage": empty}
        )
        assert event.usage == UsageInfo()


def test_usage_parser_reads_prompt_and_completion_keys():
    event = DocWorm._map_ws_event(
        "done",
        {
            "msg_id": "msg-1",
            "usage": {
                "prompt_tokens": 11,
                "completion_tokens": 7,
                "total_tokens": 18,
            },
        },
    )

    assert event.usage is not None
    assert event.usage.prompt_tokens == 11
    assert event.usage.completion_tokens == 7
    assert event.usage.total_tokens == 18


# ---------------------------------------------------------------------------
# dw_ API key routing
# ---------------------------------------------------------------------------


def _lower_headers(request):
    return {name.lower(): value for name, value in request.headers.items()}


def test_dw_dev_key_sends_x_api_key_and_no_bearer(monkeypatch):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {"documents": []} if request.url.path == "/v1/documents" else {"chats": []}
        ),
    )
    dw = DocWorm(api_key="dw_dev_test", base_url="https://api.example.test")

    dw.list_documents()
    dw.list_chats()

    assert [r.url.path for r in recorded] == ["/v1/documents", "/v1/chats"]
    for request in recorded:
        headers = _lower_headers(request)
        assert headers["x-api-key"] == "dw_dev_test"
        assert "authorization" not in headers


def test_dw_stage_key_uses_x_api_key(monkeypatch):
    recorded = mock_http(monkeypatch, lambda request: json_response({"documents": []}))
    dw = DocWorm(api_key="dw_stage_test", base_url="https://api.example.test")

    dw.list_documents()

    headers = _lower_headers(recorded[0])
    assert headers["x-api-key"] == "dw_stage_test"
    assert "authorization" not in headers


def test_ws_auth_frame_dw_dev_uses_api_key():
    dw = DocWorm(api_key="dw_dev_test", base_url="https://api.example.test")

    assert dw._ws_auth_frame() == {"type": "auth", "api_key": "dw_dev_test"}


# ---------------------------------------------------------------------------
# folders
# ---------------------------------------------------------------------------


def test_create_folder_posts_name_and_parses_camel_case(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "folder": {
                    "folderId": "folder-1",
                    "name": "Bench",
                    "description": "archives",
                    "indexStatus": "created",
                    "nFiles": 2,
                    "nSections": 9,
                    "totalBytes": 1234,
                    "buildSeconds": 1.5,
                }
            },
            status_code=201,
        ),
    )

    folder = client.create_folder("Bench", description="archives")

    request = recorded[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/folders"
    assert json.loads(request.content) == {
        "name": "Bench",
        "description": "archives",
    }
    assert isinstance(folder, Folder)
    assert folder.folder_id == "folder-1"
    assert folder.name == "Bench"
    assert folder.index_status == "created"
    assert (folder.n_files, folder.n_sections, folder.total_bytes) == (2, 9, 1234)
    assert folder.build_seconds == 1.5


def test_get_folder_parses_archives(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "folder": {
                    "folderId": "folder-1",
                    "name": "Bench",
                    "indexStatus": "ready",
                    "sourceCounts": {"pdf": 2, "docx": 1},
                    "processedArchives": 2,
                    "processedFiles": 3,
                },
                "archives": [
                    {"filename": "a.zip", "path": "archives/a.zip"},
                    {"filename": "b.tar.gz", "path": "archives/b.tar.gz"},
                ],
            }
        ),
    )

    folder = client.get_folder("folder-1")

    assert recorded[0].method == "GET"
    assert recorded[0].url.path == "/v1/folders/folder-1"
    assert folder.folder_id == "folder-1"
    assert folder.index_status == "ready"
    assert folder.source_counts == {"pdf": 2, "docx": 1}
    assert folder.processed_archives == 2
    assert folder.processed_files == 3
    assert folder.archives == [
        {"filename": "a.zip", "path": "archives/a.zip"},
        {"filename": "b.tar.gz", "path": "archives/b.tar.gz"},
    ]


def test_list_folders_parses_list(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "folders": [
                    {"folderId": "folder-1", "name": "One"},
                    {"folderId": "folder-2", "name": "Two"},
                ]
            }
        ),
    )

    folders = client.list_folders()

    assert recorded[0].method == "GET"
    assert recorded[0].url.path == "/v1/folders"
    assert [f.folder_id for f in folders] == ["folder-1", "folder-2"]
    assert all(isinstance(f, Folder) for f in folders)


def test_upload_folder_archive_uses_signed_put(monkeypatch, client, tmp_path):
    archive = tmp_path / "data.zip"
    archive.write_bytes(b"PK\x03\x04archive-bytes")

    def responder(request):
        if request.url.host == "signed.example":
            return httpx.Response(200)
        return json_response(
            {
                "uploads": [
                    {
                        "filename": "data.zip",
                        "path": "archives/data.zip",
                        "url": "https://signed.example/put/1",
                    }
                ]
            }
        )

    recorded = mock_http(monkeypatch, responder)

    result = client.upload_folder_archive("folder-1", archive)

    assert recorded[0].method == "POST"
    assert recorded[0].url.path == "/v1/folders/folder-1/uploads"
    assert json.loads(recorded[0].content) == {
        "filenames": ["data.zip"],
        "content_type": "application/zip",
    }
    put = recorded[1]
    assert put.method == "PUT"
    assert str(put.url) == "https://signed.example/put/1"
    assert put.headers["content-type"] == "application/zip"
    assert put.content == b"PK\x03\x04archive-bytes"
    assert result == {
        "filename": "data.zip",
        "path": "archives/data.zip",
        "url": "https://signed.example/put/1",
        "size": len(b"PK\x03\x04archive-bytes"),
    }


def test_upload_folder_archive_falls_back_to_multipart(monkeypatch, client, tmp_path):
    archive = tmp_path / "x.zip"
    archive.write_bytes(b"zip-bytes")

    def responder(request):
        if request.url.path.endswith("/upload"):
            return json_response(
                {"filename": "x.zip", "path": "archives/x.zip", "size": 9}
            )
        return json_response({"uploads": [{"filename": "x.zip"}]})

    recorded = mock_http(monkeypatch, responder)

    result = client.upload_folder_archive("folder-1", archive)

    assert recorded[1].method == "POST"
    assert recorded[1].url.path == "/v1/folders/folder-1/upload"
    assert recorded[1].headers["content-type"].startswith("multipart/form-data")
    assert b'name="file"; filename="x.zip"' in recorded[1].content
    assert b"zip-bytes" in recorded[1].content
    assert result["filename"] == "x.zip"
    assert result["path"] == "archives/x.zip"
    assert result["size"] == len(b"zip-bytes")


def test_index_folder_posts_to_index(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response({"status": "building", "folder_id": "folder-1"}),
    )

    result = client.index_folder("folder-1", force=True)

    request = recorded[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/folders/folder-1/index"
    assert request.url.params.get("force") == "true"
    assert result == {"status": "building", "folder_id": "folder-1"}


def test_wait_for_folder_returns_ready(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {"folder": {"folderId": "folder-1", "indexStatus": "ready"}, "archives": []}
        ),
    )

    folder = client.wait_for_folder("folder-1", timeout=5, poll_interval=0)

    assert isinstance(folder, Folder)
    assert folder.index_status == "ready"
    assert len(recorded) == 1


def test_wait_for_folder_raises_on_failed(monkeypatch, client):
    mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "folder": {
                    "folderId": "folder-1",
                    "indexStatus": "failed",
                    "error": "bad archive",
                },
                "archives": [],
            }
        ),
    )

    with pytest.raises(RuntimeError, match="folder index failed: bad archive"):
        client.wait_for_folder("folder-1", timeout=5, poll_interval=0)


def test_warm_folder_posts_to_warm(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response({"status": "warming", "folder_id": "folder-1"}),
    )

    result = client.warm_folder("folder-1", timeout=12.5)

    request = recorded[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/folders/folder-1/warm"
    assert result == {"status": "warming", "folder_id": "folder-1"}


def test_delete_folder_uses_delete(monkeypatch, client):
    recorded = mock_http(monkeypatch, lambda request: json_response({"deleted": True}))

    result = client.delete_folder("folder-1")

    assert recorded[0].method == "DELETE"
    assert recorded[0].url.path == "/v1/folders/folder-1"
    assert result == {"deleted": True}


# ---------------------------------------------------------------------------
# projects
# ---------------------------------------------------------------------------


def test_create_project_posts_folder_ids(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "project": {
                    "projectId": "proj-1",
                    "name": "Bench",
                    "folderIds": ["folder-1", "folder-2"],
                    "allowCrossProjectShare": True,
                }
            },
            status_code=201,
        ),
    )

    project = client.create_project(
        "Bench",
        description="desc",
        folder_ids=["folder-1", "folder-2"],
        allow_cross_project_share=True,
    )

    request = recorded[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/projects"
    assert json.loads(request.content) == {
        "name": "Bench",
        "description": "desc",
        "folder_ids": ["folder-1", "folder-2"],
        "allow_cross_project_share": True,
    }
    assert isinstance(project, Project)
    assert project.project_id == "proj-1"
    assert project.folder_ids == ["folder-1", "folder-2"]
    assert project.allow_cross_project_share is True


def test_get_project_and_list_projects_parse_camel_case(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: (
            json_response({"project": {"projectId": "proj-1", "name": "One"}})
            if request.url.path == "/v1/projects/proj-1"
            else json_response(
                {
                    "projects": [
                        {"projectId": "proj-1", "name": "One"},
                        {"projectId": "proj-2", "name": "Two"},
                    ]
                }
            )
        ),
    )

    project = client.get_project("proj-1")
    projects = client.list_projects()

    assert recorded[0].url.path == "/v1/projects/proj-1"
    assert recorded[1].url.path == "/v1/projects"
    assert project.project_id == "proj-1"
    assert project.name == "One"
    assert [p.project_id for p in projects] == ["proj-1", "proj-2"]
    assert all(isinstance(p, Project) for p in projects)


def test_delete_project_uses_delete(monkeypatch, client):
    recorded = mock_http(monkeypatch, lambda request: json_response({"deleted": True}))

    result = client.delete_project("proj-1")

    assert recorded[0].method == "DELETE"
    assert recorded[0].url.path == "/v1/projects/proj-1"
    assert result == {"deleted": True}


# ---------------------------------------------------------------------------
# query folder/project scopes
# ---------------------------------------------------------------------------


def test_query_sends_folder_id_and_model(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "answer": "a",
                "citations": [],
                "reasoning_traces": [],
                "sub_questions": [],
                "nodes_retrieved": 0,
                "iterations": 0,
            }
        ),
    )

    result = client.query(
        "what is it?", folder_id="folder-1", model="gemini-2.0", timeout=42
    )

    body = json.loads(recorded[0].content)
    assert body["folderId"] == "folder-1"
    assert body["model"] == "gemini-2.0"
    assert "file_id" not in body
    assert "file_ids" not in body
    assert result.answer == "a"


def test_query_sends_project_id(monkeypatch, client):
    recorded = mock_http(
        monkeypatch,
        lambda request: json_response(
            {
                "answer": "a",
                "citations": [],
                "reasoning_traces": [],
                "sub_questions": [],
                "nodes_retrieved": 0,
                "iterations": 0,
            }
        ),
    )

    client.query("what is it?", project_id="proj-1")

    body = json.loads(recorded[0].content)
    assert body["projectId"] == "proj-1"
    assert "file_id" not in body
    assert "file_ids" not in body
    assert "folderId" not in body


def test_query_rejects_multiple_scopes(monkeypatch, client):
    recorded = mock_http(monkeypatch, lambda request: json_response({"answer": "a"}))

    with pytest.raises(ValueError, match="at most one of"):
        client.query("q", file_id="file-1", folder_id="folder-1")

    with pytest.raises(ValueError, match="at most one of"):
        client.query("q", folder_id="folder-1", project_id="proj-1")

    assert recorded == []
