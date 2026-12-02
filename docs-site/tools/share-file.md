# share_file

Save a file from ChatGPT, such as an image it generated or one you uploaded to the chat, into Hive memory. ChatGPT can't put a file's bytes into a tool call. It hands the tool a short-lived download link instead, and Hive fetches the file itself, so the bytes **never pass through the model**.

`share_file` is built for ChatGPT. Other clients can ignore it: clients with a shell should use [`blob_upload_url`](/tools/blob-upload-url), and small files can go through [`remember_blob`](/tools/remember-blob).

## Parameters

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `key` | string | Yes | Key to store the file under. Same path-like convention as [`remember`](/tools/remember). Re-using a key replaces that file. |
| `file` | object | Yes | The file to share. ChatGPT fills this in; see [The `file` object](#the-file-object). |
| `tags` | list of strings | No | Tags for the memory. |
| `ttl_seconds` | integer | No | Seconds until the memory expires. Must be positive. Defaults to 30 days. Cannot be combined with `pin`. |
| `pin` | boolean | No | `true` keeps the file until it is forgotten (no expiry). Default `false`. Cannot be combined with `ttl_seconds`. |

### The `file` object

The tool declares `_meta["openai/fileParams"] = ["file"]`, which tells ChatGPT (Apps SDK) to fill `file` with a file from the conversation. The advertised schema for `file` is exactly this object, with no other properties allowed:

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `download_url` | string | Yes | Short-lived HTTPS link to the file on OpenAI's file host. |
| `file_id` | string | Yes | ChatGPT's ID for the file. Recorded in the activity log. |
| `mime_type` | string | No | ChatGPT's idea of the file type. Hive doesn't trust it: the stored type comes from the file's bytes. |
| `file_name` | string | No | The file's original name. |

```json
{
  "key": "project/brand/logo-v2",
  "file": {
    "download_url": "https://files.oaiusercontent.com/file-…?se=…&sig=…",
    "file_id": "file-…",
    "mime_type": "image/png",
    "file_name": "logo.png"
  },
  "tags": ["brand"]
}
```

The handler also accepts a bare `https://` URL string in place of the object. It is fetched under the same rules, so it only works for allow-listed hosts.

## Result

| Field | Description |
| --- | --- |
| `key` | The memory's key. |
| `status` | `stored` (new memory) or `updated` (replaced an existing file at `key`). |
| `content_type` | The image type detected from the file's bytes. |
| `size` | Size in bytes. |
| `sha256` | Hex SHA-256 of the stored bytes. |
| `tags` | The memory's tags. |
| `expires_at` | When the memory expires (ISO 8601, UTC), or `null` if pinned. |
| `version` | The memory's optimistic-lock version token. |

## Using it in ChatGPT

1. Connect Hive to ChatGPT in Developer mode. See [Connect your MCP client → ChatGPT](/getting-started/connect-client#chatgpt).
2. Generate an image, or upload one to the chat.
3. Ask ChatGPT to save it:

   ```
   Save this image to Hive as "project/brand/logo-v2" and tag it "brand".
   ```

   ChatGPT calls `share_file` and attaches the file object.
4. Any other agent connected to the same workspace can now [`recall`](/tools/recall) the image, or get a [`blob_download_url`](/tools/blob-download-url) to save it to disk.

## Behaviour

- Only images are accepted: PNG, JPEG, GIF, WebP and SVG, up to 10 MB. The type is detected from the file's magic bytes. A file that isn't one of these is rejected (`File rejected: …`) and nothing is stored.
- If `key` already holds a memory in another workspace, the call fails with `Key '…' is already in use.` If the memory is in your workspace, it is **replaced**: same `memory_id`, new bytes, tags and expiry.
- Files expire after 30 days unless `ttl_seconds` or `pin=true` says otherwise.
- The write appears in the activity log as a memory created or updated, with the source host and `file_id`.
- If `file` has no usable `download_url` (for example a bare file ID or name), the call fails with a message saying the file object is needed.

## Security rules for the fetch

Hive downloads `download_url` from its own servers, so the URL is treated as untrusted input. A fetch that breaks any of these rules fails with `Could not fetch the file: …` and nothing is stored.

- **HTTPS only**, on the default port (443). URLs with embedded credentials or an IP address in place of a hostname are refused.
- **Host allow-list.** The host must match `HIVE_SHARE_FILE_ALLOWED_HOSTS` (see [Configuration](#configuration)). By default that is OpenAI's user-content hosts, `*.oaiusercontent.com`.
- **Public addresses only.** Hive resolves the hostname itself and **every** DNS answer must be a public address: no loopback, private, link-local, carrier-grade NAT, multicast or reserved ranges. The connection is then pinned to the vetted address (TLS still verifies the real hostname), so a second DNS answer can't swap in an internal address between the check and the connection.
- **Redirects are re-checked.** Hive never follows a redirect automatically. Each hop is validated from scratch (scheme, port, host allow-list, DNS), with at most 3 redirects.
- **Bounded time.** 5-second connect timeout, 15-second read timeout and a 25-second overall deadline.
- **Bounded size.** The body is streamed and cut off at 10 MB, so a missing or false `Content-Length` can't get past the cap. A declared `Content-Length` over the limit is refused before any download.
- **Nothing extra is sent.** No cookies, credentials or proxy settings go with the request.
- **The URL isn't logged.** It carries a signature, so Hive logs only its host.

## Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `HIVE_SHARE_FILE_ALLOWED_HOSTS` | `*.oaiusercontent.com` | Comma-separated hosts `share_file` may fetch from. An entry is either an exact hostname (`files.example.com`) or `*.` plus a domain (`*.example.com`), which matches any subdomain but not the bare domain. Matching is case-insensitive. |
| `HIVE_BLOB_DEFAULT_TTL_SECONDS` | `2592000` (30 days) | Default lifetime of files saved by `share_file` and by `blob_upload_url` + `blob_commit` when neither `ttl_seconds` nor `pin` is given. |

These are server settings for whoever runs the Hive deployment. On hosted Hive they are fixed.

## Limits

| Limit | Value |
| --- | --- |
| Supported types | PNG, JPEG, GIF, WebP, SVG (checked against the file's magic bytes) |
| Maximum file size | 10 MB |
| Allowed source hosts | `*.oaiusercontent.com` by default |
| Redirects | At most 3, each re-validated |
| Timeouts | 5 s connect, 15 s read, 25 s overall |
| Default memory lifetime | 30 days, unless `ttl_seconds` or `pin=true` is given |
| Required scope | `memories:write` |

## Related tools

- [`blob_upload_url` / `blob_commit`](/tools/blob-upload-url): upload a file from disk in clients with a shell
- [`blob_download_url`](/tools/blob-download-url): download a file memory to disk
- [`remember_blob`](/tools/remember-blob): store a small file by sending its Base64 bytes through the tool call
- [`recall`](/tools/recall): show a stored image to the model
