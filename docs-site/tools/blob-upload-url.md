# blob_upload_url and blob_commit

Upload an image straight from disk into Hive. The file's bytes go from the client's shell to storage over HTTPS and **never pass through the model**. Use this instead of [`remember_blob`](/tools/remember-blob) whenever the agent can run a shell command (Claude Code, Codex, any agent with a terminal).

It takes three steps:

1. **`blob_upload_url`**: declare the file's exact size and SHA-256. Hive reserves the key and returns a short-lived upload URL plus the headers the upload must send.
2. **Upload**: `PUT` the file to that URL. The result's `curl` field is a ready-made command; substitute the file path.
3. **`blob_commit`**: Hive re-checks the uploaded bytes and only then makes them a memory.

## blob_upload_url

### Parameters

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `key` | string | Yes | Key the file will be stored under once committed. Same path-like convention as [`remember`](/tools/remember). |
| `content_type` | string | Yes | One of `image/png`, `image/jpeg`, `image/gif`, `image/webp`, `image/svg+xml`. Case-insensitive; parameters such as `; charset=…` are dropped, and `image/jpg` / `image/pjpeg` are accepted as `image/jpeg`. |
| `size` | integer | Yes | Exact file size in bytes, from 1 to 10 MB (10,485,760 bytes). |
| `sha256` | string | Yes | Hex SHA-256 of the file (64 characters, any case), e.g. the first field of `shasum -a 256 <file>`. |
| `tags` | list of strings | No | Tags for the committed memory. |
| `ttl_seconds` | integer | No | Seconds until the committed memory expires. Must be positive. Defaults to 30 days. Cannot be combined with `pin`. |
| `pin` | boolean | No | `true` keeps the file until it is forgotten (no expiry). Default `false`. Cannot be combined with `ttl_seconds`. |

### Result

| Field | Description |
| --- | --- |
| `key` | The reserved key. |
| `upload_id` | ID of this upload reservation. |
| `method` | Always `PUT`. |
| `url` | Presigned upload URL, valid for **15 minutes**. Treat it as a secret until it expires. |
| `host` | The host `url` points at: `{bucket}.s3.us-east-1.amazonaws.com` (`hive-memory-blobs.s3.us-east-1.amazonaws.com` on hosted Hive). |
| `headers` | The headers the `PUT` must send, exactly as given: `Content-Type` and `x-amz-checksum-sha256` (the SHA-256 in base64). |
| `expires_at` | When the upload URL stops accepting the `PUT` (ISO 8601, UTC). |
| `content_type` | The normalised content type. |
| `size` | The declared size in bytes. |
| `sha256` | The declared SHA-256, lower-cased hex. |
| `memory_expires_at` | When the committed memory will expire, or `null` when `pin=true`. |
| `curl` | A ready-to-run upload command. Replace `<path>` with the file path. |
| `next_step` | A one-line reminder of what to do next. |

### Behaviour

- **Everything is validated before anything is reserved**: the content type must be on the image allow-list, `size` must be in range, `sha256` must be a 64-character hex digest, and `pin` / `ttl_seconds` must not both be set.
- **The key is reserved for your workspace.** While a reservation is live, a client in another workspace can't reserve or commit the same key. Calling `blob_upload_url` again for the same key from your own workspace replaces the earlier reservation, and the earlier URL's upload can no longer be committed.
- If the key already holds a memory in another workspace, the call fails with `Key '…' is already in use.` If the memory is in your workspace, committing replaces it.
- Memory-count and storage quotas are checked when the URL is issued and again at commit.
- **S3 itself enforces the declaration.** `Content-Type`, `Content-Length` and `x-amz-checksum-sha256` are all signed into the URL, so S3 rejects a body of the wrong size, type or hash before storing it. `Content-Length` isn't in `headers` because `curl --upload-file` and HTTP libraries set it from the file.
- The upload lands in a pending area. It is **not** a memory yet: `recall`, `list_memories` and the management UI don't see it until it is committed.

## blob_commit

### Parameters

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `key` | string | Yes | The key passed to `blob_upload_url`. |

### Result

| Field | Description |
| --- | --- |
| `key` | The memory's key. |
| `status` | `stored` (new memory) or `updated` (replaced an existing file at `key`). |
| `content_type` | The image type detected from the file's bytes. |
| `size` | Size in bytes. |
| `sha256` | Hex SHA-256 of the stored bytes. |
| `tags` | The memory's tags, from the `blob_upload_url` call. |
| `expires_at` | When the memory expires (ISO 8601, UTC), or `null` if pinned. |
| `version` | The memory's optimistic-lock version token. |

### Behaviour

- **Commit within 75 minutes** of calling `blob_upload_url`: the 15-minute upload window plus a 60-minute grace period. After that the reservation is gone and `blob_commit` answers `No pending upload for key '…'`. Only a client in the same workspace as the one that requested the URL can commit it.
- If nothing has been uploaded yet (the `PUT` never happened, or S3 rejected it), `blob_commit` reports that and **keeps the reservation**. Re-run the upload while the URL is still valid, then commit again.
- Hive then re-checks the uploaded bytes itself:
  - **size**: exactly the declared `size`, and at most 10 MB;
  - **checksum**: the SHA-256 matches the declared `sha256`;
  - **type**: the real format, read from the file's magic bytes, is an allowed image type and matches the declared `content_type`.

  If any check fails, the uploaded bytes and the reservation are **discarded**. Request a new upload URL to try again.
- On success the bytes are stored as an image memory at `key` (`value_type="image"`), with the tags and expiry given to `blob_upload_url`. An existing file at `key` is **replaced**: same `memory_id`, new bytes, tags and expiry.
- The write appears in the activity log as a memory created or updated.

### SVG files

An SVG is accepted when its root element is `<svg`, after any XML declaration, comments or doctype. Download links always serve files with `Content-Disposition: attachment`, so a browser never renders an SVG inline from one.

## Examples

Ask the agent:

```
Upload ./diagram.png to Hive as "project/myapp/diagram" without sending it
through the conversation. Tag it "diagram".
```

What the agent does, step by step:

```bash
FILE=diagram.png

# 1. Measure the file.
SIZE=$(stat -f%z "$FILE")      # macOS
# SIZE=$(stat -c%s "$FILE")    # Linux
SHA=$(shasum -a 256 "$FILE" | cut -d' ' -f1)
echo "$SIZE $SHA"
```

```
blob_upload_url(
  key="project/myapp/diagram",
  content_type="image/png",
  size=48213,
  sha256="9f2c…e41a",
  tags=["diagram"],
)
```

```json
{
  "key": "project/myapp/diagram",
  "upload_id": "…",
  "method": "PUT",
  "url": "https://hive-memory-blobs.s3.us-east-1.amazonaws.com/pending/…?X-Amz-Algorithm=…",
  "host": "hive-memory-blobs.s3.us-east-1.amazonaws.com",
  "headers": {
    "Content-Type": "image/png",
    "x-amz-checksum-sha256": "nyw…QaE="
  },
  "expires_at": "2026-12-01T21:15:00+00:00",
  "content_type": "image/png",
  "size": 48213,
  "sha256": "9f2c…e41a",
  "memory_expires_at": "2026-12-31T21:00:00+00:00",
  "curl": "curl --fail-with-body -sS --upload-file <path> -H 'Content-Type: image/png' -H 'x-amz-checksum-sha256: nyw…QaE=' 'https://hive-memory-blobs.s3.us-east-1.amazonaws.com/pending/…'",
  "next_step": "PUT the file (exactly 48213 bytes) with both headers, then call blob_commit(key='project/myapp/diagram') to verify it and make the memory visible."
}
```

```bash
# 2. Run the returned curl with the file path filled in.
curl --fail-with-body -sS --upload-file "$FILE" \
  -H 'Content-Type: image/png' \
  -H 'x-amz-checksum-sha256: nyw…QaE=' \
  'https://hive-memory-blobs.s3.us-east-1.amazonaws.com/pending/…'
```

A successful upload answers HTTP 200 with an empty body. `--fail-with-body` makes curl exit non-zero and print S3's error if the upload is rejected.

```
blob_commit(key="project/myapp/diagram")
```

```json
{
  "key": "project/myapp/diagram",
  "status": "stored",
  "content_type": "image/png",
  "size": 48213,
  "sha256": "9f2c…e41a",
  "tags": ["diagram"],
  "expires_at": "2026-12-31T21:00:00+00:00",
  "version": "2026-12-01T21:01:12.345678+00:00"
}
```

To keep the file indefinitely, pass `pin=true` to `blob_upload_url`. For a one-day working file, pass `ttl_seconds=86400`.

## Limits

| Limit | Value |
| --- | --- |
| Supported types | PNG, JPEG, GIF, WebP, SVG (checked against the file's magic bytes) |
| Maximum file size | 10 MB (10,485,760 bytes). The bytes go straight to S3, so the MCP request-size ceiling that limits `remember_blob` doesn't apply. |
| Upload URL lifetime | 15 minutes |
| Commit window | 75 minutes after `blob_upload_url` (15-minute upload window + 60-minute grace) |
| Default memory lifetime | 30 days, unless `ttl_seconds` or `pin=true` is given |
| Uncommitted uploads | Deleted automatically by a storage lifecycle rule about a day later |
| Required scope | `memories:write` (both tools) |

## Related tools

- [`blob_download_url`](/tools/blob-download-url): download a file memory to disk the same way, bytes never touching the model
- [`share_file`](/tools/share-file): the ChatGPT route for saving a generated or uploaded image
- [`remember_blob`](/tools/remember-blob): store a small file by sending its Base64 bytes through the tool call
- [`recall`](/tools/recall): show a stored image to the model
- [`forget`](/tools/forget): delete a file memory
