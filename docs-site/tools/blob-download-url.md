# blob_download_url

Get a short-lived link to save a file memory to disk. [`recall`](/tools/recall) shows an image to the model; `blob_download_url` gives a client with a shell a plain HTTPS URL it can `curl` to a file, so the bytes **never pass through the model**.

## Parameters

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `key` | string | Yes | Key of the image or blob memory to download. |
| `expires_in` | integer | No | Seconds the link stays valid, from 60 to 3600. Default 300 (5 minutes). |

## Result

| Field | Description |
| --- | --- |
| `key` | The memory's key. |
| `method` | Always `GET`. |
| `url` | Presigned download URL. Anyone holding it can download the file until it expires, so treat it as a secret. |
| `host` | The host `url` points at: `{bucket}.s3.us-east-1.amazonaws.com` (`hive-memory-blobs.s3.us-east-1.amazonaws.com` on hosted Hive). |
| `expires_at` | When the link expires (ISO 8601, UTC). |
| `expires_in` | The link lifetime in seconds. |
| `content_type` | The file's MIME type. |
| `size` | Size in bytes. |
| `sha256` | Hex SHA-256 of the file, to verify the download against. |
| `filename` | Suggested filename, also sent in the response's `Content-Disposition`. |
| `curl` | A ready-to-run download command: `curl --fail -sS -o <filename> '<url>'`. |
| `verify` | The matching check: `shasum -a 256 <filename>` and the hash to expect. |

## Behaviour

- Works for any binary memory (`value_type` `image` or `blob`), including files stored with [`remember_blob`](/tools/remember-blob), [`blob_commit`](/tools/blob-upload-url) and [`share_file`](/tools/share-file).
- Fails with an error for:
  - a missing, expired or other-workspace key: `No memory found for key '…'`;
  - a text memory: `Memory '…' is not a file (value_type=…); use recall`;
  - a redacted memory: there is nothing to download.
- **One stable host, no redirects.** Every link points at the regional bucket host returned in `host`. It is a plain `GET` with no headers or credentials to add, and S3 answers it directly. If your client runs in a sandbox with a network allow-list, allow that single host.
- **Served as an attachment.** The response carries the stored `Content-Type` and `Content-Disposition: attachment; filename="<filename>"`, so a browser downloads the file rather than rendering it. This applies to SVG files too.
- `filename` comes from the last segment of the key. Characters outside `A–Z a–z 0–9 . _ -` become `_`, and the extension for the content type (`.png`, `.jpg`, `.gif`, `.webp`, `.svg`) is added if missing. For example, `project/myapp/diagram` becomes `diagram.png`.
- `sha256` is recorded when the file is written. For files stored before Hive recorded checksums, it is computed from the stored bytes when the link is requested.
- **The link is never stored.** Hive doesn't save or log the URL. The activity log records the request as a recall of the key, with `via: blob_download_url` and the `expires_in` used.
- **A link can stop working before `expires_at`.** Links are signed with the server's temporary AWS credentials. When those credentials rotate, the link stops working early and S3 answers it with a 4xx error. Request a new link rather than retrying the old one.

## Examples

Ask the agent:

```
Save the "project/myapp/diagram" image from Hive to ./diagram.png and check it.
```

What the agent does:

```
blob_download_url(key="project/myapp/diagram")
```

```json
{
  "key": "project/myapp/diagram",
  "method": "GET",
  "url": "https://hive-memory-blobs.s3.us-east-1.amazonaws.com/…?X-Amz-Algorithm=…",
  "host": "hive-memory-blobs.s3.us-east-1.amazonaws.com",
  "expires_at": "2026-12-01T21:05:00+00:00",
  "expires_in": 300,
  "content_type": "image/png",
  "size": 48213,
  "sha256": "9f2c…e41a",
  "filename": "diagram.png",
  "curl": "curl --fail -sS -o diagram.png 'https://hive-memory-blobs.s3.us-east-1.amazonaws.com/…'",
  "verify": "shasum -a 256 diagram.png  # expect 9f2c…e41a"
}
```

```bash
# Download. --fail turns an expired or rejected link into a non-zero exit
# instead of saving S3's error XML as the file.
curl --fail -sS -o diagram.png 'https://hive-memory-blobs.s3.us-east-1.amazonaws.com/…'

# Verify. Prints "diagram.png: OK" when the hash matches.
echo "9f2c…e41a  diagram.png" | shasum -a 256 -c -
```

For a slow connection or a large file, ask for a longer link: `blob_download_url(key="…", expires_in=1800)`.

## Limits

| Limit | Value |
| --- | --- |
| Link lifetime | 60–3600 seconds, default 300 (may end earlier, see above) |
| Host | `{bucket}.s3.us-east-1.amazonaws.com` only, no redirects |
| Applies to | `image` and `blob` memories |
| Required scope | `memories:read` |

## Related tools

- [`blob_upload_url` / `blob_commit`](/tools/blob-upload-url): upload a file the same way
- [`share_file`](/tools/share-file): save a ChatGPT file into Hive
- [`recall`](/tools/recall): show a stored image to the model instead of saving it
- [`list_memories`](/tools/list-memories): find file memories by tag
