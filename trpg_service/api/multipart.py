from __future__ import annotations

from dataclasses import dataclass
from email.parser import BytesParser
from email.policy import default
from urllib.parse import parse_qs

from fastapi import HTTPException, Request


MAX_MULTIPART_BYTES = 25 * 1024 * 1024


@dataclass(frozen=True)
class MultipartFile:
    filename: str
    content_type: str | None
    content: bytes


async def parse_multipart_request(request: Request) -> tuple[dict[str, str], dict[str, MultipartFile]]:
    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" not in content_type.casefold():
        raise HTTPException(status_code=415, detail="expected_multipart_form_data")
    body = await request.body()
    if len(body) > MAX_MULTIPART_BYTES:
        raise HTTPException(status_code=413, detail="upload_too_large")
    message = BytesParser(policy=default).parsebytes(
        (
            f"Content-Type: {content_type}\r\n"
            "MIME-Version: 1.0\r\n"
            "\r\n"
        ).encode("utf-8")
        + body
    )
    if not message.is_multipart():
        raise HTTPException(status_code=400, detail="invalid_multipart_body")

    fields: dict[str, str] = {}
    files: dict[str, MultipartFile] = {}
    for part in message.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        name = part.get_param("name", header="content-disposition")
        if not isinstance(name, str) or not name:
            continue
        payload = part.get_payload(decode=True) or b""
        filename = part.get_filename()
        if filename is None:
            charset = part.get_content_charset() or "utf-8"
            fields[name] = payload.decode(charset, errors="replace")
            continue
        files[name] = MultipartFile(
            filename=filename,
            content_type=part.get_content_type(),
            content=payload,
        )
    return fields, files


async def parse_request_fields(request: Request) -> dict[str, str]:
    content_type = request.headers.get("content-type", "").casefold()
    if "multipart/form-data" in content_type:
        fields, _ = await parse_multipart_request(request)
        return fields
    if "application/json" in content_type:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="invalid_json_body")
        return {
            str(key): str(value)
            for key, value in payload.items()
            if value is not None
        }
    if "application/x-www-form-urlencoded" in content_type:
        body = await request.body()
        if len(body) > MAX_MULTIPART_BYTES:
            raise HTTPException(status_code=413, detail="request_too_large")
        parsed = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
        return {
            key: values[-1]
            for key, values in parsed.items()
            if values
        }
    raise HTTPException(status_code=415, detail="unsupported_request_content_type")
